"use strict";
// Todo contenido de documentos se inserta con textContent: nunca como HTML.
const TOKEN = document.querySelector('meta[name=token]').content;
const $ = id => document.getElementById(id);
const el = (tag, props = {}, ...kids) => {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (k === "class") n.className = v; else if (k.startsWith("on")) n.addEventListener(k.slice(2), v);
    else if (k === "text") n.textContent = v; else if (v === false) continue; else n.setAttribute(k, v === true ? "" : v);
  }
  n.append(...kids.filter(k => k !== null && k !== undefined));
  return n;
};
const LEVEL = {xml: "XML", consenso: "consenso", mayoria: "mayoría", unico: "un solo motor", conflicto: "conflicto",
  aritmetica: "elegido por cuadre", memoria: "validado antes (mismo RUC)", no_cuadra: "no cuadra", sin_dato: "sin dato"};
const CONF = {alta: "Alta", media: "Media", baja: "Baja", verificada: "Verificada", sin_dato: "Sin dato"};
const CONFHELP = "Confianza = qué tan probable es que el valor leído sea correcto: acuerdo entre motores independientes, historial de aciertos, y validaciones (RUC, cuadre de montos, formato). Alta ≥ 85 %, Media 60–85 %, Baja < 60 %.";
function conf(c, extra = "") {
  if (!c || c.nivel === undefined || c.nivel === null) return el("span", {class: "muted", text: "—"});
  const p = c.p === null || c.p === undefined ? "" : Math.round(c.p * 100) + " %";
  const why = c.explicacion || (c.motivos || []).join(" · ");
  return el("span", {class: "conf " + c.nivel, title: why},
    el("i", {style: `width:${c.nivel === "verificada" ? 100 : Math.round((c.p || 0) * 100)}%`}),
    el("b", {text: (CONF[c.nivel] || c.nivel) + (p && c.nivel !== "verificada" ? " " + p : "") + extra}));
}
const NAME = {numero: "Serie-número", tipo_documento: "Tipo", emisor: "Emisor", ruc_emisor: "RUC emisor",
  direccion_emisor: "Dirección emisor", receptor: "Receptor", ruc_receptor: "RUC receptor", fecha_emision: "Fecha emisión",
  fecha_vencimiento: "Vencimiento", moneda: "Moneda", forma_pago: "Forma de pago", subtotal: "Subtotal", igv: "IGV",
  total: "Total", pendiente: "Neto pendiente", detraccion: "Detracción"};
const STATUS = {validado: ["revisada", "Revisada ✓", "Ya la confirmaste tú: es la versión final."],
  pendiente: ["porrevisar", "Por revisar", "El OCR ya la leyó, pero nadie la ha confirmado. Abre «2 · Validar»."],
  error: ["noleida", "No se pudo leer", "El archivo no se pudo abrir o leer."],
  fallido: ["noleida", "No se pudo leer", "Todos los motores fallaron con este archivo."],
  sin_procesar: ["", "Sin leer", "Cargada, aún sin procesar. Pulsa «Procesar pendientes»."]};
const money = v => v === null || v === undefined ? "—" : Number(v).toLocaleString("es-PE", {minimumFractionDigits: 2, maximumFractionDigits: 2});
let state = null, doc = null, page = 1, touched = false, busy = false;

async function api(path, body, raw) {
  const opt = {headers: {"X-Token": TOKEN}};
  if (body !== undefined) { opt.method = "POST"; opt.body = raw ? body : JSON.stringify(body); }
  const r = await fetch("/api/" + path, opt);
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(j.error || r.statusText);
  return j;
}
function toast(msg) {
  const t = $("toast"); t.textContent = msg; t.hidden = false;
  clearTimeout(t._h); t._h = setTimeout(() => t.hidden = true, 5000);
}
const label = id => id === "comite" ? "Comité (votación)" : (state.engines.find(e => e.id === id)?.label || id);
const pct = v => v === null || v === undefined ? "—" : (100 * v).toFixed(1) + " %";
const table = (node, head, rows) => node.replaceChildren(
  el("thead", {}, el("tr", {}, ...head.map(h => h instanceof Node ? el("th", {}, h) : el("th", {text: h})))), el("tbody", {}, ...rows));
const cells = values => values.map(v => v instanceof Node ? el("td", {}, v) : el("td", {text: v ?? "—"}));
const tag = (cls, text, title) => el("span", {class: "tag " + cls, text, ...(title ? {title} : {})});
// Misma factura (RUC + serie-número) en otro archivo: aquí se dice cuál, y cuál es la original
function repeated(x) {
  if (!x.repeated_with) return "—";
  const names = x.repeated_with.join(", ");
  const text = x.is_copy ? `Copia de «${x.repeated_with[0]}»` : `Original · también en: ${names}`;
  return el("span", {title: "Mismo RUC emisor y mismo serie-número en otro archivo. En el Resumen y en los totales solo cuenta la original (la primera que cargaste)."},
    tag(x.is_copy ? "porrevisar" : "", x.is_copy ? "Copia" : "Original"), el("small", {class: "rep", text}),
    x.group ? el("button", {class: "btn ghost", type: "button", text: "Ver y comparar", onclick: e => { e.stopPropagation(); comparar(x.group).catch(err => toast(err.message)); }}) : null);
}

// Las facturas repetidas se ven lado a lado, con su imagen, para confirmar que de verdad son la misma
const CMP_CAMPOS = [["numero", "Serie-número"], ["ruc_emisor", "RUC emisor"], ["emisor", "Emisor"], ["fecha_emision", "Fecha"], ["moneda", "Moneda"], ["total", "Total"], ["lineas", "Líneas"]];
async function comparar(shas) {
  const filas = shas.map(s => state.docs.find(d => d.sha === s)).filter(Boolean);
  const cols = filas.map(x => {
    const vista = ["pdf", "image"].includes(x.kind)
      ? el("img", {class: "cmpimg", alt: "Imagen de " + x.name, src: `/api/page/${x.sha}/1?t=${encodeURIComponent(TOKEN)}`})
      : el("pre", {class: "cmptxt", text: "Cargando…"});
    if (vista.tagName === "PRE") api(`page/${x.sha}/1`).then(r => { vista.textContent = r.text || "(sin texto)"; }).catch(() => { vista.textContent = "(sin vista previa)"; });
    const datos = CMP_CAMPOS.map(([k, n]) => {
      const distinto = new Set(filas.map(o => String(o[k] ?? ""))).size > 1;
      return el("tr", {}, el("th", {text: n}), el("td", {class: distinto ? "dif" : "", text: x[k] ?? "—"}));
    });
    return el("div", {class: "cmpcol"}, el("h4", {text: (x.is_copy ? "Copia · " : "Original · ") + x.name}), vista, el("table", {}, ...datos),
      el("button", {class: "btn", type: "button", text: "Abrir en Validar", onclick: () => { $("cmp").close(); open(x.sha); }}));
  });
  $("cmpbody").replaceChildren(...cols);
  $("cmp").showModal();
}

function renderEngines() {
  const box = $("engines");
  const known = new Set([...box.querySelectorAll("input")].map(i => i.value));
  if (state.engines.every(e => known.has(e.id))) return;
  box.replaceChildren(...state.engines.map(e => {
    const c = el("input", {type: "checkbox", value: e.id});
    c.checked = e.available; c.disabled = true;
    return el("label", {class: e.available ? "" : "off"}, c, el("span", {text: e.label},
      el("small", {text: e.note || (e.heavy ? "Lento en CPU: minutos por página" : e.available ? "Disponible" : "")})));
  }), ...state.notes.map(n => el("p", {class: "muted", text: n})));
}

// Filtros múltiples: dentro de un grupo basta una opción marcada (O); entre grupos deben cumplirse todos (Y)
const GRUPOS = [
  ["Confianza", [["alta", "Alta"], ["media", "Media"], ["baja", "Baja"], ["verificada", "Verificada"]], x => x.nivel_conf],
  ["Revisión", [["pendiente", "Por revisar"], ["validado", "Revisada"], ["error", "Con error"]], x => x.status === "fallido" ? "error" : x.status],
  ["Marcas", [["conflicto", "Con conflicto"], ["copia", "Copia de otra"], ["alertas", "Con alertas"], ["palabras", "Palabras por revisar"]],
    x => [x.conflicts && "conflicto", x.is_copy && "copia", (x.issues || x.failed) && "alertas", x.suggestions && "palabras"].filter(Boolean)],
  ["Tipo", null, x => x.kind],
];
let verFilas = 100;  // la tabla muestra de a 100 filas: con 1000 facturas, dibujar todo bloqueaba la página
const seleccion = new Set();  // facturas marcadas con la casilla para reprocesar
const filtros = new Map(GRUPOS.map(g => [g[0], new Set()]));
let textoFiltro = "";
const pasaFiltros = x => (!textoFiltro || (x.name || "").toLowerCase().includes(textoFiltro)) && GRUPOS.every(([n, , val]) => {
  const sel = filtros.get(n); if (!sel.size) return true;
  const v = val(x); return (Array.isArray(v) ? v : [v]).some(k => sel.has(k));
});
function renderFiltros(d) {
  const grupos = GRUPOS.map(([n, ops, val]) => {
    const opciones = ops || [...new Set(d.map(val).filter(Boolean))].sort().map(k => [k, k]);
    for (const k of [...filtros.get(n)]) if (!opciones.some(o => o[0] === k)) filtros.get(n).delete(k);
    return el("fieldset", {}, el("legend", {text: n, ...(n === "Confianza" ? {title: CONFHELP} : {})}), ...opciones.map(([k, t]) => el("label", {class: "chip"},
      el("input", {type: "checkbox", checked: filtros.get(n).has(k), onchange: e => { e.target.checked ? filtros.get(n).add(k) : filtros.get(n).delete(k); verFilas = 100; renderDocs(); }}), " " + t)));
  });
  const activo = textoFiltro || [...filtros.values()].some(s => s.size);
  const caja = $("filtros").querySelector("input[type=search]");
  const busca = caja || el("input", {type: "search", placeholder: "Buscar por nombre de archivo…", "aria-label": "Buscar archivo",
    oninput: e => { textoFiltro = e.target.value.trim().toLowerCase(); verFilas = 100; renderDocs(); }});
  const enfocado = document.activeElement === busca;
  $("filtros").replaceChildren(busca, ...grupos, el("button", {class: "btn ghost", type: "button", hidden: !activo, text: "Quitar filtros", onclick: () => {
    filtros.forEach(s => s.clear()); textoFiltro = ""; busca.value = ""; verFilas = 100; renderDocs(); }}),
    el("span", {class: "muted", text: activo ? `${d.filter(pasaFiltros).length} de ${d.length} archivos` : ""}));
  if (enfocado) busca.focus();
}
// Orden de revisión: primero las pendientes con MÁS desconfianza (menor confianza; a igualdad, más campos por revisar);
// después las ya revisadas. Así «siguiente» siempre lleva a lo más urgente.
const desconfianza = x => 1 - (x.confianza ?? 0);
function colaRevision() {
  const ok = state.docs.filter(x => !x.error);
  const pend = ok.filter(x => x.status === "pendiente").sort((a, b) =>
    desconfianza(b) - desconfianza(a) || (b.conf_debiles || []).length - (a.conf_debiles || []).length || a.name.localeCompare(b.name));
  return [...pend, ...ok.filter(x => x.status !== "pendiente" && x.status !== "validado"), ...ok.filter(x => x.status === "validado")];
}
function renderConocimiento() {
  const c = state.conocimiento; if (!c) return;
  const l = c.local, r = c.respaldo;
  $("conoinfo").textContent = `Aquí: ${l.validaciones} factura(s) revisada(s), ${l.reglas} regla(s), ${l.plantillas} plantilla(s) de emisor.` +
    (r ? ` Respaldo guardado (${r.creado}): ${r.validaciones} revisiones, ${r.reglas} reglas, ${r.plantillas} plantillas en «${c.carpeta}».` : ` Aún sin respaldo en «${c.carpeta || "—"}».`);
  $("pkgback").hidden = !(r && (r.validaciones > l.validaciones || r.reglas > l.reglas));
}
// Actualiza solo lo que cambia al marcar casillas (contador, filas, casilla general): sin rehacer toda la tabla
function marcar() {
  const d = state.docs, n = seleccion.size, rev = d.filter(x => seleccion.has(x.sha) && x.status === "validado").length;
  $("reproc").textContent = `Reprocesar seleccionados (${n})`; $("reproc").disabled = !n;
  $("selinfo").textContent = n ? (rev ? `${rev} ya revisada(s) no se tocarán` : "") : "";
  for (const tr of $("docs").querySelectorAll("tbody tr[data-sha]")) {
    const on = seleccion.has(tr.dataset.sha);
    tr.classList.toggle("sel", on); const c = tr.querySelector("input[type=checkbox]"); if (c) c.checked = on;
  }
  const t = $("selall"); if (t) { const sh = d.filter(pasaFiltros); t.checked = sh.length > 0 && sh.every(x => seleccion.has(x.sha)); }
}
function renderDocs() {
  const d = state.docs;
  const kpi = (v, t) => el("div", {class: "kpi"}, el("b", {text: v}), el("span", {class: "muted", text: t}));
  $("kpis").replaceChildren(Object.assign(kpi("—", ""), {id: "kpieta", hidden: true}), kpi(d.length, "archivos"), kpi(d.filter(x => x.status === "validado").length, "revisadas ✓"),
    kpi(d.filter(x => x.status === "pendiente").length, "por revisar"),
    kpi(d.filter(x => x.nivel_conf === "alta").length, "confianza alta (OCR)"),
    kpi(d.filter(x => x.nivel_conf === "media").length, "confianza media"),
    kpi(d.filter(x => x.nivel_conf === "baja").length, "confianza baja"),
    kpi(d.filter(x => x.conflicts).length, "con campos en conflicto"),
    kpi(d.filter(x => x.is_copy).length, "copias de otra factura"),
    kpi(d.filter(x => x.status === "error" || x.status === "fallido").length, "no se pudieron leer"));
  pintarEta(state.progress);
  renderFiltros(d);
  const shown = d.filter(pasaFiltros);
  for (const k of [...seleccion]) if (!d.some(x => x.sha === k)) seleccion.delete(k);
  const todos = el("input", {type: "checkbox", title: "Seleccionar / quitar todos los que cumplen el filtro (no solo los visibles)", "aria-label": "Seleccionar todos",
    onchange: e => { shown.forEach(x => e.target.checked ? seleccion.add(x.sha) : seleccion.delete(x.sha)); marcar(); }});
  todos.id = "selall";
  marcar();
  table($("docs"), [todos, "Archivo", "Tipo", "Revisión", "Confianza", "Campos a revisar", "Copia de otra factura", "Lectura", "Serie-número", "RUC emisor", "Emisor", "Fecha", "Moneda", "Total", "Líneas", "Descripción (por línea)", "Alertas"],
    [...shown.slice(0, verFilas).map(x => el("tr", {class: "click" + (seleccion.has(x.sha) ? " sel" : ""), "data-sha": x.sha, onclick: () => x.error ? toast(x.error) : open(x.sha)}, ...cells([
      el("input", {type: "checkbox", "aria-label": "Seleccionar " + x.name, ...(seleccion.has(x.sha) ? {checked: true} : {}),
        onclick: e => e.stopPropagation(), onchange: e => { e.target.checked ? seleccion.add(x.sha) : seleccion.delete(x.sha); marcar(); }}),
      x.name, x.kind, tag(STATUS[x.status][0], STATUS[x.status][1], STATUS[x.status][2]),
      x.nivel_conf ? conf({nivel: x.nivel_conf, p: x.confianza, motivos: x.conf_motivos, explicacion: x.conf_texto}) : "—",
      x.status === "validado" ? "—" : (x.conf_debiles || []).map(f => NAME[f]).join(", ") || "—", repeated(x),
      x.mapping, x.numero, x.ruc_emisor, x.emisor, x.fecha_emision, x.moneda, x.total, x.lineas,
      el("div", {class: "glosa", text: x.descripcion || "—", title: x.descripcion || ""}),
      x.error || [x.conflicts ? "conflictos: " + x.conflicts : "", x.issues ? "observaciones: " + x.issues : "", x.suggestions ? "palabras por revisar: " + x.suggestions : "",
        x.failed ? "motores con fallo: " + x.failed : ""].filter(Boolean).join(" · ") || "—"]))),
      ...(shown.length > verFilas ? [el("tr", {}, el("td", {colspan: 17},
        el("span", {class: "muted", text: `Mostrando ${verFilas} de ${shown.length}  `}),
        el("button", {class: "btn ghost", type: "button", text: "Mostrar 100 más", onclick: () => { verFilas += 100; renderDocs(); }}), " ",
        el("button", {class: "btn ghost", type: "button", text: `Mostrar todas (${shown.length})`, onclick: () => { verFilas = Infinity; renderDocs(); }})))] : [])]);
  const sel = $("pick");
  sel.replaceChildren(...colaRevision().map(x => el("option", {value: x.sha,
    text: `${x.status === "validado" ? "✓ " : x.confianza != null ? Math.round(100 * x.confianza) + "% · " : ""}${x.name}`})));
  if (doc) sel.value = doc.sha;
}

function renderModels() {
  const r = state.ranking, c = r.champion;
  $("champion").replaceChildren(el("h2", {text: "Modelo recomendado"}),
    el("p", {}, c.engine ? el("b", {text: label(c.engine) + "  "}) : null, tag(c.status, c.status.replace("_", " "))),
    el("p", {class: "muted", text: c.message}));
  table($("ranking"), ["Motor", "Docs", "Exactitud", "Críticos", "Límite 95 % (críticos)", "Errados", "Omitidos", "Docs perfectos", "Veces elegido", "Seg. mediana"],
    r.table.map(x => el("tr", {}, ...cells([label(x.engine), x.docs, pct(x.accuracy), pct(x.critical_accuracy), pct(x.critical_low),
      x.wrong, x.missed, x.doc_exact, x.picked, x.median_seconds]))));
  table($("byfield"), ["Campo", "Motor", "Aciertos"], Object.entries(r.by_field).map(([f, v]) =>
    el("tr", {}, ...cells([NAME[f], (v.tied.length > 1 ? "Empate: " : "") + v.tied.map(label).join(", "), `${v.ok} / ${v.n}`]))));
}

let sondeo = null, ultimaCompleta = 0, doneVisto = -1;
// Mientras se procesa solo se consulta el avance (barato). La tabla completa se rehace como mucho cada 8 s y solo si hubo avance:
// con muchas facturas, rehacerla cada segundo dejaba la página y el servidor ocupados.
const dur = s => s === null || s === undefined ? "—" : s < 60 ? `${Math.max(1, Math.round(s))} s` : s < 3600 ? `${Math.round(s / 60)} min` : `${Math.floor(s / 3600)} h ${String(Math.round(s % 3600 / 60)).padStart(2, "0")} min`;
// KPI «tiempo estimado de la ejecución actual»: transcurrido + lo que falta según lo que tarda cada motor en esta máquina
function pintarEta(p) {
  const rp = $("rampill"); if (rp && p.ram_mb !== undefined) rp.textContent = `RAM ${p.ram_mb >= 1024 ? (p.ram_mb / 1024).toFixed(1) + " GB" : p.ram_mb + " MB"}`;
  pintarCarga();
  const k = $("kpieta"); if (!k) return;
  const run = p.total_estimado !== null && p.total_estimado !== undefined && p.done < p.total;
  k.hidden = !run && (p.ultima === null || p.ultima === undefined);
  k.querySelector("b").textContent = run ? dur(p.total_estimado) : dur(p.ultima);
  k.querySelector("span").textContent = run ? `tiempo estimado de la ejecución actual · va ${dur(p.transcurrido)}, faltan ~${dur(p.restante)}` : "duración de la última ejecución";
}
const textoProgreso = (p, extra) => `${p.done}/${p.total} · ${p.current}${extra}` + (p.restante ? ` · faltan ~${dur(p.restante)} (total ~${dur(p.total_estimado)})` : "");
async function sondear() {
  const p = await api("progress");
  $("bar").style.width = (p.total ? 100 * p.done / p.total : 0) + "%";
  $("ptext").textContent = textoProgreso(p, p.total - p.done > 1 ? " · en cola: " + (p.total - p.done - 1) : "");
  pintarEta(p);
  if (p.done >= p.total || (p.done !== doneVisto && Date.now() - ultimaCompleta > 8000)) return refresh();
  sondeo = setTimeout(() => sondear().catch(e => toast(e.message)), 1500);
}  // un solo ciclo de consulta aunque se encolen varias carpetas seguidas
async function refresh() {
  clearTimeout(sondeo);
  state = await api("state");
  renderEngines(); renderDocs(); renderModels(); renderActivity().catch(() => {}); renderConocimiento();
  const p = state.progress, running = p.done < p.total;
  $("progress").hidden = !running;
  $("bar").style.width = (p.total ? 100 * p.done / p.total : 0) + "%";
  $("ptext").textContent = textoProgreso(p, p.total - p.done > 0 ? " · en cola: " + (p.total - p.done - 1) : "");
  pintarEta(p);
  if (running) { busy = true; ultimaCompleta = Date.now(); doneVisto = p.done; sondeo = setTimeout(() => sondear().catch(e => toast(e.message)), 1500); }
  else if (busy) {
    busy = false;
    toast(p.errors ? `Terminado. ${p.errors} lecturas fallaron en algún motor (los demás sí leyeron). Abre la factura en «Validar» para ver cuál y por qué.` : "Procesamiento terminado");
    if (doc && !touched) await load(doc.sha);
  }
}

// ---- actividad visible (menú izquierdo)
// ---- barra de avance de operaciones largas (guardar validación, exportar) con tiempos por fase
const op = {t: null};
function opMostrar(titulo, pct, detalle, fases = [], clase = "") {
  const b = $("opbar"); clearTimeout(op.t); b.hidden = false; b.className = clase;
  $("optitle").textContent = titulo; $("opfill").style.width = Math.max(2, Math.min(100, pct)) + "%"; $("oppct").textContent = Math.round(pct) + " %";
  $("opdet").textContent = detalle || ""; $("opfases").textContent = fases.map(f => `${f.fase}: ${f.segundos.toFixed(2)} s`).join(" · ");
}
const opOcultar = ms => { clearTimeout(op.t); op.t = setTimeout(() => { $("opbar").hidden = true; }, ms); };
const seg = ms => (ms / 1000).toFixed(ms < 10000 ? 2 : 1);
const ICONO = {carga: "📥", proceso: "⚙️", revision: "✅", exportar: "📤", reglas: "🧠", limpieza: "🧹", aviso: "⚠️"};
let carga = null;   // {quien, i, n, t0} mientras se suben archivos
function pintarCarga() {
  const c = $("cargacard"), p = state?.progress;
  const proc = p && p.done < p.total;
  c.hidden = !carga && !proc;
  if (c.hidden) return;
  c.className = carga ? "" : "proc";
  if (carga) {
    const t = (Date.now() - carga.t0) / 1000, v = carga.i / Math.max(t, 0.1), falta = v > 0 ? (carga.n - carga.i) / v : null;
    c.replaceChildren(el("b", {text: `📥 Cargando ${carga.quien}`}), el("div", {class: "bar"}, el("i", {style: `width:${100 * carga.i / carga.n}%`})),
      el("span", {text: `${carga.i} de ${carga.n} archivos`}), el("small", {text: `${v.toFixed(1)} archivos/s · van ${dur(t)}${falta ? ` · faltan ~${dur(falta)}` : ""}`}));
  } else {
    c.replaceChildren(el("b", {text: "⚙️ Leyendo con los modelos"}), el("div", {class: "bar"}, el("i", {style: `width:${100 * p.done / p.total}%`})),
      el("span", {text: `${p.done} de ${p.total} lecturas`}), el("small", {text: `${p.current || ""}${p.restante ? ` · faltan ~${dur(p.restante)}` : ""}`}));
  }
}
let enCurso = null;
async function renderActivity() {
  const items = (await api("actividad")).items;
  const fecha = t => { const [d, h] = t.split(" "); return (d === new Date().toLocaleDateString("sv") ? "" : d.split("-").reverse().join("/") + " ") + h.slice(0, 5); };
  pintarCarga();
  $("actlist").replaceChildren(...items.map(i => el("li", {class: i.tipo, title: i.t + "\n" + i.texto}, el("span", {class: "ic", text: ICONO[i.tipo] || "•"}), i.texto, el("small", {text: fecha(i.t)}))));
}
setInterval(() => renderActivity().catch(() => {}), 8000);  // exportaciones y otros eventos que no recargan la página
const registrar = async texto => { try { await api("actividad", {texto}); } catch (e) { /* el registro nunca frena la carga */ } };
const ruta = f => f.webkitRelativePath || f._path || f.name;
const IGNORAR = /^(\.|thumbs\.db$|desktop\.ini$)/i;

async function upload(list, origen = "archivos") {
  const files = [...list].filter(f => !IGNORAR.test(f.name));
  if (!files.length) { toast("No hay archivos para cargar"); return; }
  const carpetas = [...new Set(files.map(ruta).filter(r => r.includes("/")).map(r => r.split("/")[0]))];
  const esCarpeta = origen === "carpeta" || carpetas.length > 0;
  const quien = esCarpeta ? (carpetas.length === 1 ? `Carpeta «${carpetas[0]}»` : `Carpetas ${carpetas.slice(0, 3).map(c => "«" + c + "»").join(", ")}${carpetas.length > 3 ? "…" : ""}`)
    : files.length === 1 ? `Archivo «${files[0].name}»` : `${files.length} archivos`;
  const shas = [], repetidos = [];
  let bad = 0, known = 0, enviadas = 0, ultimoPanel = 0;
  const auto = $("auto").checked;
  for (const [i, f] of files.entries()) {
    carga = {quien, i: i + 1, n: files.length, t0: carga?.t0 || Date.now()};
    if (Date.now() - ultimoPanel > 700) { ultimoPanel = Date.now(); pintarCarga(); }  // el panel no se pide en cada archivo
    toast(`Cargando ${i + 1}/${files.length}: ${f.name}`);
    // el OCR arranca mientras se sigue cargando: no espera a que termine una carpeta de cientos de archivos
    if (auto && shas.length - enviadas >= 25) { const lote = shas.slice(enviadas); enviadas = shas.length; api("process", {shas: lote, lote: true}).catch(() => {}); }
    try {
      const r = await api("upload?name=" + encodeURIComponent(ruta(f)), f, true);
      for (const a of r.added) { if (a.error) bad++; else { shas.push(a.sha); if (a.duplicate) { known++; if (repetidos.length < 5) repetidos.push(`«${a.name}» es igual a «${a.existing}»`); } } }
    } catch (e) { bad++; toast(`${f.name}: ${e.message}`); }
  }
  const nuevos = shas.length - known;
  const detalle = `${nuevos} nuevo(s)${known ? `, ${known} ya cargado(s) antes` : ""}${bad ? `, ${bad} con error` : ""}`;
  const resumen = esCarpeta ? `${quien} cargada${carpetas.length > 1 ? "s" : ""}: ${files.length} archivos (${detalle})`
    : files.length === 1 ? `${quien} cargado${known ? " (ya estaba cargado)" : ""}${bad ? " con error" : ""}`
    : `${quien} cargados: ${files.slice(0, 4).map(f => f.name).join(", ")}${files.length > 4 ? "…" : ""} (${detalle})`;
  carga = null; pintarCarga();
  await registrar(resumen + (repetidos.length ? `. Archivos idénticos, no se guardan de nuevo: ${repetidos.join("; ")}` : ""));
  if (auto && shas.length > enviadas) await api("process", {shas: shas.slice(enviadas)});
  toast(`${nuevos} nuevos${known ? `, ${known} ya cargados antes (no se repite lo que está al día)` : ""}${bad ? `, ${bad} con error` : ""}`);
  await refresh();
}

// Arrastrar una carpeta: el navegador solo entrega la carpeta; se recorre su contenido
async function recorrer(entry, out) {
  if (entry.isFile) {
    const f = await new Promise((ok, no) => entry.file(ok, no));
    f._path = entry.fullPath.replace(/^\//, ""); out.push(f);
  } else if (entry.isDirectory) {
    const rd = entry.createReader();
    for (;;) {
      const lote = await new Promise((ok, no) => rd.readEntries(ok, no));
      if (!lote.length) break;
      for (const e of lote) await recorrer(e, out);
    }
  }
}

function tab(name) {
  for (const b of document.querySelectorAll("nav button")) b.classList.toggle("on", b.dataset.tab === name);
  for (const s of document.querySelectorAll("main > section")) s.hidden = s.id !== "tab-" + name;
  if (name === "diagnostico") guard(renderDiagnostics)();
  if (name === "salud") guard(renderSalud)(); else clearTimeout(saludT);
  if (name === "resumen") guard(renderSummary)();
  if (name === "revision" && !doc) {
    const first = state.docs.find(d => d.status === "pendiente") || state.docs.find(d => !d.error);
    if (first) open(first.sha);
  }
}
function bars(node, rows, series, fmt = money) {
  // rows: [{label, values:[n,...]}]; series: nombres. Barras CSS, sin librerías externas.
  const max = Math.max(1, ...rows.flatMap(r => r.values));
  const legend = series.length > 1 ? [el("div", {class: "legend"}, ...series.map((n, k) =>
    el("span", {text: "■ " + n, style: "color:" + ["#12708a", "#d98b1a", "#6a8caf"][k]})))] : [];
  const lines = (rows.length ? rows : [{label: "Sin datos todavía", values: series.map(() => 0)}]).flatMap(r =>
    r.values.map((v, k) => el("div", {class: "hbar"}, el("span", {text: k ? "" : r.label, title: r.label}),
      el("i", {class: ["", "b", "c"][k], style: `width:${100 * v / max}%;min-width:${v ? 2 : 0}px`}), el("b", {text: fmt(v)}))));
  node.replaceChildren(...legend, ...lines);
}
async function renderSummary() {
  const s = await api("stats");
  const kpi = (v, t) => el("div", {class: "kpi"}, el("b", {text: v}), el("span", {class: "muted", text: t}));
  $("rkpis").replaceChildren(kpi(s.facturas_unicas, "facturas distintas"), kpi(s.copias_excluidas, "copias excluidas"),
    ...s.monedas.map(m => kpi(`${m.moneda} ${money(m.total)}`, `${m.facturas} facturas · IGV ${money(m.igv)}`)),
    kpi(s.sin_total, "sin total legible"), kpi(s.sin_fecha, "sin fecha legible"));
  const mon = s.monedas_graf;
  bars($("gmes"), s.por_mes.meses.map((m, i) => ({label: m, values: mon.map(c => s.por_mes.valores[c][i])})), mon);
  bars($("gemi"), s.top_emisores.map(e => ({label: `${e.emisor || e.ruc} (${e.facturas})`, values: mon.map(c => e.totales[c])})), mon);
  bars($("gest"), Object.entries(s.estado).map(([k, v]) => ({label: k, values: [v]})), ["Facturas"], String);
  const c = s.confianza, k = s.calibracion;
  $("rconf").replaceChildren(
    kpi(`${c.alta} de ${c.leidas}`, `facturas con confianza ALTA (${c.alta_pct} %)`), kpi(c.media, "confianza media"),
    kpi(c.baja, "confianza baja: revisar primero"), kpi(c.verificada, "verificadas por una persona"));
  bars($("gconf"), [["Alta", c.alta], ["Media", c.media], ["Baja", c.baja], ["Verificada", c.verificada]].map(([l, v]) => ({label: l, values: [v]})), ["Facturas"], String);
  $("gcal").replaceChildren(el("p", {class: "muted", text: k.facturas
    ? `Con ${k.facturas} facturas revisadas: de las que el OCR marcó con cada nivel, este porcentaje salió sin correcciones en campos clave.` + (k.orientativo ? " Con menos de 20 revisadas es solo orientativo." : "")
    : "Aún no hay facturas revisadas: los porcentajes son una estimación sin calibrar. Al validar facturas se compararán con los aciertos reales."}),
    ...k.niveles.map(n => el("div", {}, el("b", {text: `${CONF[n.nivel]}: `}), `${n.facturas} facturas · confianza media ${Math.round(100 * n.confianza_media)} % · sin correcciones ${Math.round(100 * n.sin_correcciones)} %`)));
  bars($("glec"), s.lectura.map(x => ({label: x.nivel, values: [x.campos]})), ["Campos"], String);
}
async function renderDiagnostics() {
  const d = await api("diagnostico");
  $("datadir").textContent = d.carpeta;
  $("rcainfo").textContent = d.documentos_validados
    ? `Sobre ${d.documentos_validados} documentos validados. Detalle en reporte_rca.md.`
    : "Valida facturas para ver por qué falla cada motor.";
  table($("rca"), ["Motor", "Campo", "Causa", "Errores", "De"], d.resumen.slice(0, 40).map(r =>
    el("tr", {}, ...cells([label(r.motor), NAME[r.campo], el("span", {title: d.causas[r.causa], text: d.causas[r.causa]}), r.errores, r.de]))));
  const act = (r, activa, text, cls) => el("button", {class: "btn " + cls, type: "button", text, onclick: guard(async () => {
    await api("rule_active", {patron: r.patron, campo: r.campo, activa}); await renderDiagnostics();
    toast(activa ? "Regla activada. Reprocesa para aplicarla." : "Regla desactivada. Reprocesa para dejar de aplicarla.");
  })});
  table($("rules"), ["Campo", "Etiqueta", "Docs corregidos", "Fecha", "Estado", ""], d.reglas.reglas.map(r => {
    const on = r.activa !== false;
    return el("tr", {class: on ? "" : "off"}, ...cells([NAME[r.campo], r.etiqueta, r.documentos_corregidos, r.fecha,
      tag(on ? "revisada" : "pendiente", on ? "Activa" : "Desactivada", on ? "Se aplica al leer facturas" : "Guardada pero sin aplicar"),
      el("span", {class: "row"}, on ? act(r, false, "Desactivar", "ghost") : act(r, true, "Activar", "ghost"),
        el("button", {class: "btn danger", type: "button", text: "Eliminar", onclick: guard(async () => {
          if (!confirm(`¿Eliminar la regla «${r.etiqueta}» (${NAME[r.campo]})? No se volverá a aprender sola. Queda registrada en el historial.`)) return;
          await api("forget_rule", {patron: r.patron, campo: r.campo}); await renderDiagnostics();
        })}))]));
  }));
  const ACC = {aprendida: "Aprendida", desactivada: "Desactivada", activada: "Activada", eliminada: "Eliminada"};
  table($("rulelog"), ["Fecha", "Acción", "Campo", "Etiqueta", "Detalle"], (d.historial_reglas || []).map(h =>
    el("tr", {}, ...cells([h.t, ACC[h.accion] || h.accion, NAME[h.campo] || h.campo, h.etiqueta,
      h.motivo || (h.documentos_corregidos ? `corrigió ${h.documentos_corregidos} documentos` : "")]))));
}
async function open(sha) { tab_silent(); await load(sha); }
function tab_silent() {
  for (const b of document.querySelectorAll("nav button")) b.classList.toggle("on", b.dataset.tab === "revision");
  for (const s of document.querySelectorAll("main > section")) s.hidden = s.id !== "tab-revision";
}

async function load(sha) {
  doc = await api("doc/" + sha);
  page = 1; touched = false; inicioRevision = Date.now();
  confirmaVacios = null; $("save").textContent = "Guardar validación y seguir"; $("saved").style.color = "";
  $("pick").value = sha; $("saved").textContent = ""; $("note").value = doc.validation?.note || "";
  regions = JSON.parse(JSON.stringify(doc.validation?.regions || {})); errCampo = Object.fromEntries((doc.validation?.errores_marcados || []).filter(m => m.ambito === "campo").map(m => [m.campo, m.tipo])); zonaActiva = null; $("stage").classList.remove("marcando");
  showPage(); renderFields(); pintarZonas();
}

async function showPage() {
  $("hl").style.display = "none"; pintarZonas();
  $("pageinfo").textContent = doc.kind === "fila" ? "Fila de listado" : doc.pages ? `Página ${page} de ${doc.pages}` : "XML (sin imagen)";
  const img = $("img"), txt = $("astext");
  const textual = !["pdf", "image"].includes(doc.kind);
  $("stage").hidden = textual; txt.hidden = !textual;
  if (!textual) { img.src = `/api/page/${doc.sha}/${page}?t=${encodeURIComponent(TOKEN)}`; return; }
  if (doc.kind === "xml") { txt.textContent = Object.values(doc.results)[0]?.text || "Procesa el documento para verlo"; return; }
  txt.textContent = (await api(`page/${doc.sha}/${page}`)).text;
}

function highlight(field, engines) {
  const hit = engines.map(e => doc.results[e]?.evidence?.[field]).find(e => e && e.box);
  const hl = $("hl");
  if (!hit || !["pdf", "image"].includes(doc.kind)) { hl.style.display = "none"; return; }
  if (hit.page !== page) { page = hit.page; showPage(); }
  const [x0, y0, x1, y1] = hit.box;
  Object.assign(hl.style, {display: "block", left: x0 * 100 + "%", top: y0 * 100 + "%", width: (x1 - x0) * 100 + "%", height: (y1 - y0) * 100 + "%"});
  const box = $("canvas");
  box.scrollTop = Math.max(0, y0 * $("img").clientHeight - box.clientHeight / 3);
}

// Palabras que el OCR pudo cortar o dañar («SERV CIO»): solo se sugiere; no cambia nada hasta pulsar «Aplicar»
function renderSuggestions() {
  const list = doc.suggestions || [], box = $("suggest");
  const where = {descripcion: "descripción", emisor: "emisor", receptor: "receptor", direccion_emisor: "dirección"};
  box.replaceChildren(...(list.length ? [el("p", {class: "muted", text: "El OCR pudo cortar o dañar estas palabras. Es solo una sugerencia: el texto leído no cambia hasta que pulses «Aplicar»."})] : []),
    ...list.map(s => {
      const row = el("div", {class: "sug"}, el("span", {text: `${where[s.campo]}${s.linea !== undefined ? " línea " + (s.linea + 1) : ""}: «${s.texto}» → ${s.sugerencia ? "«" + s.sugerencia + "»" : "quitar ese carácter"}  (${s.motivo})`}));
      row.append(el("button", {class: "btn ghost", type: "button", text: "Aplicar", onclick: () => {
        const target = s.campo === "descripcion" ? document.querySelector(`#items textarea[data-item="${s.linea}"]`)
                                                 : document.querySelector(`#fields input[data-field="${s.campo}"]`);
        if (!target || !target.value.includes(s.texto)) { toast("Ese texto ya cambió; no hay nada que aplicar"); row.remove(); return; }
        target.value = target.value.replace(s.texto, s.sugerencia);
        touched = true; row.remove();
      }}));
      return row;
    }));
}

let work = [];  // líneas de detalle que se están revisando (una por transacción)
const syncItems = () => document.querySelectorAll("#items [data-item]").forEach(t => {
  const i = work[+t.dataset.item], campo = t.dataset.campo || "descripcion";
  if (i) i[campo] = campo === "descripcion" ? t.value : (t.value.trim() || null);  // vacío = sin dato, no texto en blanco
});
const celda = (n, campo, i, ancho, ayuda) => el("input", {class: "numitem", "data-item": n, "data-campo": campo, value: i[campo] ?? "", title: ayuda,
  "aria-label": campo.replace("_", " ") + " de la línea " + (n + 1), style: `width:${ancho}`, inputmode: ["cantidad", "valor_unitario", "importe"].includes(campo) ? "decimal" : "text",
  oninput: () => { touched = true; }});
// ---- elegir, celda por celda, lo que dice la factura entre lo que leyó cada motor (o marcarlo en la imagen)
// ---- «Se equivocó»: el revisor señala qué tipo de error cometió el modelo (se guarda y se usa para diagnosticar y bajar confianza)
const TIPOS_ERROR = {lectura: "Caracteres mal leídos", campo_equivocado: "Tomó otro dato", inventado: "No está en la factura",
  faltante: "Está y no lo leyó", formato: "Mal formato (fecha, monto…)", fragmentado: "Cortado o mezclado", otro: "Otro"};
let errCampo = {};   // campo → tipo de error señalado en esta factura
function menuError(btn, actual, alElegir) {
  document.querySelectorAll(".candmenu").forEach(m => m.remove());
  const menu = el("div", {class: "candmenu"}, el("div", {class: "muted", text: "¿Qué hizo mal el modelo?"}),
    ...Object.entries(TIPOS_ERROR).map(([k, t]) => el("button", {type: "button", class: "cand" + (actual === k ? " sel" : ""), "data-tipo": k,
      onclick: () => { touched = true; menu.remove(); alElegir(k); }}, el("span", {text: t}))),
    actual ? el("button", {type: "button", class: "btn ghost", "data-tipo": "", text: "Quitar la marca", onclick: () => { menu.remove(); alElegir(null); }}) : null);
  document.body.append(menu);
  const r = btn.getBoundingClientRect();
  Object.assign(menu.style, {left: Math.max(8, Math.min(r.left, innerWidth - 400)) + "px", top: r.bottom + scrollY + 2 + "px"});
}
const CELDAS = {cantidad: "Cantidad", unidad: "Unidad", codigo: "Código", descripcion: "Descripción", valor_unitario: "V. unitario", importe: "Importe"};
function menuCelda(btn, n, campo) {
  document.querySelectorAll(".candmenu").forEach(m => m.remove());
  syncItems();
  const c = (work[n]._c || {})[campo] || [], actual = work[n][campo];
  const menu = el("div", {class: "candmenu"},
    el("div", {class: "muted", text: `${CELDAS[campo]} · línea ${n + 1}: elige lo que dice la factura`}),
    ...(c.length ? c.map(o => el("button", {type: "button", class: "cand" + (String(actual ?? "") === o.value ? " sel" : ""), onclick: () => {
      work[n][campo] = o.value; touched = true; menu.remove(); renderItems();
    }}, el("span", {text: o.value}), el("small", {text: o.engines.map(label).join(", ")}))) : [el("div", {class: "muted", text: "Ningún motor leyó este dato en esta línea."})]),
    el("button", {type: "button", class: "btn ghost", text: "▭ Marcarlo en la imagen", onclick: () => { menu.remove(); activarZonaCelda(n, campo); }}),
    el("button", {type: "button", class: "btn ghost errbtn" + ((work[n]._e || {})[campo] ? " on" : ""), "data-errcelda": campo,
      text: (work[n]._e || {})[campo] ? "⚑ Error señalado: " + TIPOS_ERROR[work[n]._e[campo]] + " (cambiar)" : "⚑ Se equivocó aquí",
      onclick: () => { menu.remove(); menuError(btn, (work[n]._e || {})[campo], t => { work[n]._e = {...(work[n]._e || {})}; if (t) work[n]._e[campo] = t; else delete work[n]._e[campo]; renderItems(); }); }}));
  document.body.append(menu);
  const r = btn.getBoundingClientRect();
  Object.assign(menu.style, {left: Math.max(8, Math.min(r.left, innerWidth - 400)) + "px", top: r.bottom + scrollY + 2 + "px"});
}
document.addEventListener("click", e => { if (!e.target.closest(".candmenu, .celdabtn, .errbtn")) document.querySelectorAll(".candmenu").forEach(m => m.remove()); });
const conSel = (n, campo, control) => {
  const c = (work[n]._c || {})[campo] || [];
  return el("div", {class: "celdasel"}, control,
    el("button", {class: "celdabtn" + (c.length > 1 ? " disc" : "") + ((work[n]._e || {})[campo] ? " err" : ""), type: "button",
      title: c.length > 1 ? `Los motores no coinciden (${c.length} lecturas distintas): elige la correcta o márcala en la imagen` : "Elegir entre lo que leyó cada motor o marcarlo en la imagen",
      text: ((work[n]._e || {})[campo] ? "⚑ " : "") + (c.length > 1 ? `▾ ${c.length}` : "▾"), onclick: e => menuCelda(e.currentTarget, n, campo)}));
};
function activarZonaCelda(n, campo) {
  if (!["pdf", "image"].includes(doc.kind)) { toast("Este documento no tiene imagen sobre la cual marcar"); return; }
  zonaActiva = `item:${n}:${campo}`;
  document.querySelectorAll(".zonabtn").forEach(b => b.classList.remove("on"));
  $("stage").classList.add("marcando");
  toast(`Arrastra un rectángulo sobre la imagen donde está «${CELDAS[campo]}» de la línea ${n + 1}`);
}
function renderItems() {
  table($("items"), ["Cant.", "Unidad", "Código", "Descripción (tal cual la factura)", "V. unitario", "Importe", ""],
    [...work.map((i, n) => el("tr", {}, ...cells([conSel(n, "cantidad", celda(n, "cantidad", i, "5em", "Cantidad")), conSel(n, "unidad", celda(n, "unidad", i, "5em", "Unidad")),
        conSel(n, "codigo", celda(n, "codigo", i, "8em", "Código del producto (columna aparte; no va en la descripción)")),
        conSel(n, "descripcion", el("textarea", {class: "glosa", "data-item": n, text: i.descripcion || "", oninput: () => { touched = true; }})),
        conSel(n, "valor_unitario", celda(n, "valor_unitario", i, "7em", "Valor unitario: corrígelo si se leyó mal")), conSel(n, "importe", celda(n, "importe", i, "7em", "Importe de la línea: corrígelo si se leyó mal")),
        el("button", {class: "btn danger", type: "button", title: "Esta línea no existe en la factura: quitarla", text: "Quitar línea", onclick: () => {
          syncItems(); work.splice(n, 1); touched = true;
          doc.suggestions = (doc.suggestions || []).filter(s => s.linea !== n).map(s => s.linea > n ? {...s, linea: s.linea - 1} : s);
          renderItems(); renderSuggestions();
        }})]))),
     ...doc.cuotas.map(c => el("tr", {}, ...cells(["Cuota " + c.numero, "", "vence " + c.fecha, "", c.importe, ""])))]);
  $("itemsinfo").textContent = work.length ? `${work.length} línea(s) de detalle. Quita las que no sean una transacción real.` : "Sin líneas de detalle.";
}
// ---- zonas: el revisor marca sobre la imagen dónde está la respuesta de un campo
let inicioRevision = Date.now();  // para registrar cuánto tarda cada revisión
let regions = {};            // campo → {p, box} de ESTA factura (se guardan al validar)
const FILAS = {};            // campo → controles de su fila
let zonaActiva = null;       // campo que se está marcando
function verZona(p, box, clase) {
  if (p !== page) { page = p; showPage(); }
  const hl = $("hl"), [x0, y0, x1, y1] = box;
  Object.assign(hl.style, {display: "block", left: x0 * 100 + "%", top: y0 * 100 + "%", width: (x1 - x0) * 100 + "%", height: (y1 - y0) * 100 + "%"});
  $("canvas").scrollTop = Math.max(0, y0 * $("img").clientHeight - $("canvas").clientHeight / 3);
}
function pintarZonas() {
  const capa = $("zonas");
  capa.replaceChildren(...Object.entries(regions).filter(([, r]) => r.p === page).map(([f, r]) => el("div", {class: "zona", title: NAME[f],
    style: `left:${r.box[0] * 100}%;top:${r.box[1] * 100}%;width:${(r.box[2] - r.box[0]) * 100}%;height:${(r.box[3] - r.box[1]) * 100}%`}, el("span", {text: NAME[f]}))));
}
function activarZona(f, btn) {
  if (!["pdf", "image"].includes(doc.kind)) { toast("Este documento no tiene imagen sobre la cual marcar"); return; }
  zonaActiva = zonaActiva === f ? null : f;
  document.querySelectorAll(".zonabtn").forEach(b => b.classList.toggle("on", b.dataset.field === zonaActiva));
  $("stage").classList.toggle("marcando", !!zonaActiva);
  if (zonaActiva) toast(`Arrastra un rectángulo sobre la imagen donde está «${NAME[f]}»`);
}
function iniciarZonas() {
  const stage = $("stage"), sel = $("sel");
  let ini = null;
  const rel = e => { const r = stage.getBoundingClientRect(); return [Math.min(1, Math.max(0, (e.clientX - r.left) / r.width)), Math.min(1, Math.max(0, (e.clientY - r.top) / r.height))]; };
  stage.addEventListener("mousedown", e => { if (!zonaActiva || e.button !== 0) return; e.preventDefault(); ini = rel(e); sel.style.display = "block"; });
  stage.addEventListener("mousemove", e => {
    if (!ini) return;
    const [x, y] = rel(e);
    Object.assign(sel.style, {left: Math.min(x, ini[0]) * 100 + "%", top: Math.min(y, ini[1]) * 100 + "%", width: Math.abs(x - ini[0]) * 100 + "%", height: Math.abs(y - ini[1]) * 100 + "%"});
  });
  window.addEventListener("mouseup", guard(async e => {
    if (!ini) return;
    const [x, y] = rel(e), box = [Math.min(x, ini[0]), Math.min(y, ini[1]), Math.max(x, ini[0]), Math.max(y, ini[1])];
    ini = null; sel.style.display = "none";
    if (box[2] - box[0] < 0.01 || box[3] - box[1] < 0.005) { toast("La zona es muy pequeña: arrastra sobre el texto"); return; }
    const f = zonaActiva, fila = FILAS[f];
    zonaActiva = null; stage.classList.remove("marcando"); document.querySelectorAll(".zonabtn").forEach(b => b.classList.remove("on"));
    if (f.startsWith("item:")) {   // zona de una celda de la tabla de líneas
      const [, n, campo] = f.split(":"), r = await api("zona_celda", {sha: doc.sha, page, box, columna: campo});
      const valor = r.valor ?? Object.values(r.motores)[0]?.texto;
      if (valor == null || valor === "") { toast("No se leyó texto dentro de esa zona: escribe el valor en la celda."); return; }
      syncItems();
      const w = work[+n]; w[campo] = String(valor); touched = true;
      const lect = Object.entries(r.motores).map(([m, v]) => `${label(m)}: «${v.texto}»`).join(" · ");
      w._c = {...(w._c || {}), [campo]: [{value: String(valor), engines: ["zona"]}, ...((w._c || {})[campo] || []).filter(o => o.value !== String(valor))]};
      renderItems(); toast(`${CELDAS[campo]} de la línea ${+n + 1} leído de la zona: ${String(valor).slice(0, 80)}. ${lect.slice(0, 160)}`);
      return;
    }
    const r = (await api("zona", {sha: doc.sha, field: f, page, box})).zonas[f];
    regions[f] = {p: page, box: box.map(v => +v.toFixed(4))};
    touched = true; pintarZonas();
    document.querySelector(`.zonabtn[data-field="${f}"]`).textContent = "▭ Zona ✓";
    const texto = Object.values(r.motores)[0]?.texto;
    if (r.valor == null && !texto) { toast(`No se leyó texto dentro de esa zona; la zona queda marcada para el aprendizaje. Escribe el valor en la casilla.`); return; }
    const valor = r.valor ?? texto;
    fila.input.value = valor; fila.input.dataset.engine = ""; fila.mark();
    const lecturas = Object.entries(r.motores).map(([m, v]) => `${label(m)}: «${v.texto}»`).join(" · ");
    fila.cands.querySelector(".cand.leido")?.remove();
    fila.cands.append(el("button", {class: "cand leido", type: "button", "data-value": valor, title: lecturas, onclick: () => { touched = true; fila.input.value = valor; fila.mark(); }},
      el("span", {text: valor}), el("small", {text: "▭ leído en la zona"})));
    fila.mark();
    toast(r.valor == null ? `Se tomó el texto de la zona, pero no se pudo interpretar como ${NAME[f]}: revísalo.` : `${NAME[f]} leído de la zona: ${valor}`);
  }));
}

function renderFields() {
  const blind = $("blind").checked, v = doc.validation;
  $("issues").replaceChildren(...doc.issues.map(i => el("div", {text: i})),
    ...Object.entries(doc.errors).map(([e, m]) => el("div", {text: `Falló ${label(e)}: ${m}`})));
  const engines = Object.keys(doc.results);
  if (!engines.length) {
    table($("fields"), ["Sin resultados todavía: pulsa «Reprocesar este»."], []);
    return;
  }
  const rows = state.fields.map(f => {
    const ens = doc.ensemble[f];
    const input = el("input", {"data-field": f, "aria-label": NAME[f]});
    input.value = v ? (v.truth[f] ?? "") : blind ? "" : (ens.value ?? "");
    input.addEventListener("input", () => { touched = true; input.dataset.engine = ""; mark(); });
    // agrupa motores por valor propuesto
    const groups = new Map();
    for (const e of engines) {
      const val = doc.results[e].fields[f];
      if (val === null || val === undefined) continue;
      if (!groups.has(val)) groups.set(val, []);
      groups.get(val).push(e);
    }
    let list = [...groups];
    if (blind) list.sort((a, b) => String(a[0]).localeCompare(String(b[0])));
    const buttons = list.map(([val, who]) => el("button", {class: "cand", type: "button", "data-value": val, onclick: () => {
      touched = true; input.value = val; input.dataset.engine = who[0]; mark(); highlight(f, who);
    }}, el("span", {text: val}), blind ? null : el("small", {text: who.map(label).join(" + ")})));
    const mark = () => buttons.forEach(b => b.classList.toggle("sel", b.dataset.value === input.value));
    if (v?.chosen?.[f]) input.dataset.engine = v.chosen[f];
    input.addEventListener("focus", () => highlight(f, ens.support.length ? ens.support : engines));
    mark();
    const prop = v?.ensemble_at_review?.[f], fin = v?.truth?.[f];
    const cambio = v && !blind && String(prop ?? "") !== String(fin ?? "")
      ? el("div", {class: "muted finalvs", title: "Lo que propuso el modelo al revisarla y lo que quedó como valor final: de aquí aprende el sistema",
          text: `Modelo propuso: ${prop ?? "(nada)"} → Final guardado: ${fin ?? "(vacío)"}`}) : null;
    const cands = el("div", {class: "cands"}, cambio, ...buttons);
    FILAS[f] = {input, cands, mark};
    // zona aprendida de este emisor: dónde estaba este campo en sus facturas anteriores
    const zl = doc.zonas?.[f];
    if (zl && !blind) cands.append(el("button", {class: "cand zona", type: "button", "data-value": zl.valor, title: `Zona marcada en ${zl.veces} revisión(es) de facturas de este emisor`,
      onclick: () => { touched = true; input.value = zl.valor; input.dataset.engine = ""; mark(); verZona(zl.p, zl.box, "aprendida"); }},
      el("span", {text: zl.valor}), el("small", {text: "📍 zona aprendida"})));
    const marcar = el("button", {class: "btn ghost zonabtn", type: "button", title: "Dibuja un rectángulo sobre la imagen donde está la respuesta: lee ese texto y le enseña al modelo dónde buscar",
      text: regions[f] ? "▭ Zona ✓" : "▭ Marcar zona", onclick: () => activarZona(f, marcar)});
    marcar.dataset.field = f;
    const err = el("button", {class: "btn ghost errbtn" + (errCampo[f] ? " on" : ""), type: "button", "data-errcampo": f,
      title: "Señala que el modelo se equivocó en este campo y de qué forma: sirve para diagnosticar y para desconfiar de este campo en otras facturas",
      text: errCampo[f] ? "⚑ " + TIPOS_ERROR[errCampo[f]] : "⚑ Se equivocó",
      onclick: () => menuError(err, errCampo[f], t => { if (t) errCampo[f] = t; else delete errCampo[f]; err.className = "btn ghost errbtn" + (t ? " on" : ""); err.textContent = t ? "⚑ " + TIPOS_ERROR[t] : "⚑ Se equivocó"; })});
    return el("tr", {}, el("td", {class: "name", text: NAME[f] + (state.critical.includes(f) ? " *" : "")},
      blind ? null : conf(doc.confidence?.campos?.[f]), blind ? null : el("div", {}, tag(ens.level, LEVEL[ens.level])), marcar, err), el("td", {}, input, cands));
  });
  const g = doc.confidence?.global;
  const pl = doc.plantilla;
  $("docconf").replaceChildren(...(blind || !g ? [] : [el("b", {text: "Confianza de la factura: "}), conf(g),
    el("span", {class: "muted", text: g.nivel === "verificada" ? "  Ya la revisaste." : (g.motivos?.length ? "  " + g.motivos.join(" · ") : "")})]),
    ...(blind || !pl ? [] : [el("span", {id: "plantilla", class: "muted", title: `Zonas aprendidas de ${pl.revisiones} revisión(es) de este emisor. Coinciden: ${pl.acuerdan.join(", ") || "—"}. Discrepan: ${pl.discrepan.join(", ") || "—"}`,
      text: pl.reconocida ? `  📍 Plantilla reconocida (${pl.coinciden}/${pl.comparados} campos coinciden)` : `  ⚠ Mismo emisor pero otro diseño (${pl.coinciden}/${pl.comparados}): no se usó su plantilla`})]));
  table($("fields"), ["Campo (* crítico)", "Valor final y propuestas por motor"], rows);
  work = doc.items.map((i, n) => ({...i, _c: (doc.items_cand || [])[n]}));
  for (const m of (doc.validation?.errores_marcados || [])) if (m.ambito === "celda" && work[m.linea]) work[m.linea]._e = {...(work[m.linea]._e || {}), [m.columna]: m.tipo};
  renderItems();
  renderSuggestions();
  const t = $("tpick");
  t.replaceChildren(...engines.map(e => el("option", {value: e, text: `${label(e)} · ${doc.results[e].seconds}s`})));
  const showT = () => $("transcript").textContent = [...doc.results[t.value].notes, "", doc.results[t.value].text].join("\n");
  t.onchange = showT; showT();
}

let confirmaVacios = null;   // sha para el que ya se aceptó guardar con campos críticos vacíos (sin usar confirm(): el navegador puede bloquearlo)
function aviso(msg, malo) { $("saved").textContent = msg; $("saved").style.color = malo ? "#b3261e" : ""; toast(msg); }
async function save() {
  if (!doc) { aviso("Abre primero una factura", true); return; }
  if (!Object.keys(doc.results).length) { aviso("Esta factura aún no tiene lectura de ningún motor: espera a que termine de procesarse (o usa «Reprocesar este»).", true); return; }
  if (!$("reviewer").value.trim()) { aviso("Escribe tu nombre en «Revisor» para guardar", true); $("reviewer").focus(); return; }
  const truth = {}, chosen = {};
  for (const i of document.querySelectorAll("#fields input[data-field]")) {
    truth[i.dataset.field] = i.value.trim() || null;
    if (i.dataset.engine) chosen[i.dataset.field] = i.dataset.engine;
  }
  const empty = state.critical.filter(f => !truth[f]);
  if (empty.length && confirmaVacios !== doc.sha) {
    confirmaVacios = doc.sha;
    $("save").textContent = "Sí, no existen: guardar así";
    aviso(`Campos críticos vacíos: ${empty.map(f => NAME[f]).join(", ")}. Si de verdad no existen en el documento, pulsa de nuevo para guardar; si no, complétalos.`, true);
    return;
  }
  const dirRe = /^\s*(AV|AVDA|AVENIDA|JR|JIRON|JIRÓN|CALLE|CA|PSJE?|PASAJE|ALAMEDA|MALECON|MALECÓN|CARRETERA|CARR|PROLONG|OVALO|ÓVALO|PLAZA)\b\.?\s/i;
  const marcas = t => [/\b(NRO|NUM|NÚMERO|NUMERO|N[°º])\.?\s*\d/i, /\bS\/N\b/i, /\b(MZ|MZA|MANZANA|LT|LOTE)\.?\s*[A-Z0-9]{1,4}\b/i, /\b(URB|URBANIZACI[OÓ]N|AA\.?HH|COOP|RESIDENCIAL)\b/i, /\bKM\.?\s*\d/i, /\b(DPTO|OFC?|OFICINA|INT|PISO)\.?\s*\d/i].filter(r => r.test(t)).length;
  const norm = t => (t || "").toUpperCase().replace(/[^A-Z0-9]/g, "");
  const problemas = [];
  if (truth.emisor && (dirRe.test(truth.emisor) || marcas(truth.emisor) >= 2)) problemas.push("el emisor tiene estructura de dirección");
  if (truth.emisor && truth.direccion_emisor && norm(truth.emisor) === norm(truth.direccion_emisor)) problemas.push("el emisor y su dirección son iguales");
  if (problemas.length && confirmaVacios !== doc.sha + "|sentido") {
    confirmaVacios = doc.sha + "|sentido";
    $("save").textContent = "Sí, está bien: guardar así";
    aviso(`Revisa: ${problemas.join("; ")}. El nombre del emisor no debe ser una dirección ni repetirla. Si de verdad es correcto, pulsa de nuevo para guardar.`, true);
    return;
  }
  syncItems();
  // una línea sin descripción ni montos no es una transacción: no se guarda como caja vacía
  const guardadas = work.filter(i => (i.descripcion || "").trim() || i.importe || i.valor_unitario || i.codigo);
  const items = guardadas.map(({_c, _e, ...i}) => i);
  const errores = [...Object.entries(errCampo).filter(([f]) => f in truth).map(([campo, tipo]) => ({campo, tipo})),
    ...guardadas.flatMap((i, linea) => Object.entries(i._e || {}).map(([columna, tipo]) => ({linea, columna, tipo})))];
  if (items.length < work.length) toast(`${work.length - items.length} línea(s) vacía(s) no se guardaron`);
  const zonas = Object.fromEntries(Object.entries(regions).filter(([f]) => truth[f]));  // una zona sin valor no enseña nada
  const btn = $("save"), sha = doc.sha, fases = [], T0 = performance.now();
  const paso = async (nombre, pct, fn) => {
    opMostrar("Guardando validación", pct, `${nombre}… (${seg(performance.now() - T0)} s)`, fases);
    const t = performance.now(); const r = await fn(); fases.push({fase: nombre, segundos: (performance.now() - t) / 1000}); return r;
  };
  btn.disabled = true; btn.textContent = "Guardando…";
  let servidor = null;
  try {
    const r = await paso("Enviando y aprendiendo de tus correcciones", 15, () => api("validate", {sha, truth, chosen, items, regions: zonas, errores, segundos: Math.round((Date.now() - inicioRevision) / 1000), reviewer: $("reviewer").value.trim(), note: $("note").value}));
    servidor = r.servidor_s;
  } catch (e) {
    aviso("No se guardó: " + e.message, true);     // el error queda visible junto al botón, no solo 5 s
    opMostrar("No se guardó", 100, e.message, fases, "error"); opOcultar(8000);
    return;
  } finally {
    btn.disabled = false; btn.textContent = "Guardar validación y seguir"; confirmaVacios = null;
  }
  touched = false;
  aviso("Validación guardada");
  try {
    await paso("Actualizando la lista y los indicadores", 55, () => refresh());
    const next = colaRevision().find(d => d.status === "pendiente" && d.sha !== sha);  // la más desconfiable que quede
    await paso(next ? "Abriendo la siguiente factura" : "Recargando esta factura", 85, () => load(next ? next.sha : sha));
    opMostrar("Validación guardada", 100, `Total ${seg(performance.now() - T0)} s${servidor !== null ? ` (servidor ${servidor.toFixed(2)} s)` : ""}${next ? "" : " · no quedan pendientes"}`, fases, "listo");
    opOcultar(5000);
  } catch (e) {
    aviso("Validación guardada, pero no se pudo pasar a la siguiente: " + e.message);
    opMostrar("Guardada, pero falló al pasar a la siguiente", 100, e.message, fases, "error"); opOcultar(8000);
  }
}

const guard = fn => (...a) => Promise.resolve(fn(...a)).catch(e => toast(e.message));
for (const b of document.querySelectorAll("nav button")) b.onclick = () => tab(b.dataset.tab);
$("files").onchange = guard(async e => { const l = [...e.target.files]; e.target.value = ""; await upload(l, "archivos"); });
$("folder").onchange = guard(async e => { const l = [...e.target.files]; e.target.value = ""; await upload(l, "carpeta"); });
const drop = $("drop");
drop.ondragover = e => { e.preventDefault(); drop.classList.add("over"); };
drop.ondragleave = () => drop.classList.remove("over");
drop.ondrop = guard(async e => {
  e.preventDefault(); drop.classList.remove("over");
  const entradas = [...(e.dataTransfer.items || [])].map(i => i.webkitGetAsEntry && i.webkitGetAsEntry()).filter(Boolean);  // hay que leerlas ya, antes de cualquier await
  const files = [];
  if (entradas.length) for (const en of entradas) await recorrer(en, files); else files.push(...e.dataTransfer.files);
  await upload(files, "arrastre");
});
window.addEventListener("dragover", e => e.preventDefault());
window.addEventListener("drop", e => e.preventDefault());
$("run").onclick = guard(async () => {
  const r = await api("process", {force: $("force").checked});
  toast(r.queued ? `${r.queued} tareas en cola` : "No hay nada pendiente"); await refresh();
});
$("cancel").onclick = guard(async () => { await api("cancel", {}); toast("Cancelando: termina la tarea en curso"); });
$("rerun").onclick = guard(async () => { await api("process", {shas: [doc.sha], force: true, incluir_revisadas: true}); touched = false; await refresh(); });
$("remove").onclick = guard(async () => {
  if (!confirm(`¿Quitar «${doc.name}» de la lista? Su validación y lo aprendido se conservan.`)) return;
  await api("delete", {sha: doc.sha}); doc = null; await refresh(); tab("ingesta");
});
iniciarZonas();
$("reproc").onclick = guard(async () => {
  const marcadas = state.docs.filter(x => seleccion.has(x.sha) && x.status !== "validado" && !x.error).map(x => x.sha);
  const salto = seleccion.size - marcadas.length;
  if (!marcadas.length) { toast("Las seleccionadas ya están revisadas: no se reprocesan (usa «Reprocesar este» dentro de Validar si de verdad quieres)"); return; }
  const r = await api("process", {shas: marcadas, force: true});
  toast(`${r.queued} tareas en cola para ${marcadas.length} factura(s)` + (salto ? `; ${salto} no se tocaron (revisadas o con error)` : ""));
  seleccion.clear(); await refresh();
});
$("cmpclose").onclick = () => $("cmp").close();
$("additem").onclick = () => { if (!doc) return; syncItems(); work.push({cantidad: null, unidad: null, codigo: null, descripcion: "", valor_unitario: null, importe: null}); touched = true; renderItems(); };
$("purge").onclick = guard(async () => {
  const a = state.aprendizaje || {facturas_validadas: 0, reglas: 0};
  if (!confirm("Se vaciará la lista de facturas, sus archivos y sus resultados.\n\nSe CONSERVA lo aprendido: " +
      `${a.facturas_validadas} facturas validadas y ${a.reglas} reglas. ¿Continuar?`)) return;
  await api("delete", {all: true}); doc = null; await refresh();
});
$("resetlearn").onclick = guard(async () => {
  const a = state.aprendizaje || {facturas_validadas: 0, reglas: 0};
  if (!confirm(`Se borrará TODO, incluido lo aprendido (${a.facturas_validadas} facturas validadas y ${a.reglas} reglas). Antes se guarda una copia de seguridad del aprendizaje (podrás reincorporarla). ¿Continuar?`)) return;
  if (prompt("Para confirmar escribe: REINICIAR") !== "REINICIAR") return;
  await api("delete", {all: true, learning: true}); doc = null; await refresh();
});
async function exportar(fmt) {
  const T0 = performance.now();
  opMostrar(`Exportando ${fmt.toUpperCase()}`, 2, "Iniciando…");
  const {id} = await api("export_start", {formato: fmt});
  for (;;) {
    const e = await api("export_status?id=" + id);
    const pct = e.estado === "en_curso" ? 100 * e.hecho / e.total : 100;
    if (e.estado === "error") { opMostrar("Falló la exportación", 100, e.error, e.fases, "error"); opOcultar(10000); throw new Error(e.error); }
    if (e.estado === "listo") {
      opMostrar(`Exportación lista (${fmt.toUpperCase()})`, 100, `${e.nombre} · ${e.kb} KB · ${e.segundos} s en total · guardado también en la carpeta outputs`, e.fases, "listo");
      const a = el("a", {href: `/api/export_file?id=${id}&t=${encodeURIComponent(TOKEN)}`, download: e.nombre}); document.body.append(a); a.click(); a.remove();
      opOcultar(7000); renderActivity().catch(() => {}); return;
    }
    opMostrar(`Exportando ${fmt.toUpperCase()}`, pct, `${e.fase} · ${e.segundos} s${e.restante ? ` · faltan ~${dur(e.restante)}` : ""}`, e.fases);
    await new Promise(r => setTimeout(r, 350));
  }
}
const spark = (svg, vals, max) => {
  const m = max || Math.max(1, ...vals) * 1.15, n = Math.max(2, vals.length);
  svg.replaceChildren(Object.assign(document.createElementNS("http://www.w3.org/2000/svg", "polyline"), {}));
  svg.firstChild.setAttribute("points", vals.map((v, i) => `${(400 * i / (n - 1)).toFixed(1)},${(88 - 86 * v / m).toFixed(1)}`).join(" "));
};
let saludT = null;
async function renderSalud() {
  clearTimeout(saludT);
  const s = await api("salud"), a = s.ahora, gb = mb => mb >= 1024 ? (mb / 1024).toFixed(1) + " GB" : Math.round(mb) + " MB";
  const lvl = {bien: "ok", alto: "porrevisar", critico: "revisar"}[s.nivel];
  const sem = $("salsem"); sem.className = "tag " + lvl; sem.textContent = {bien: "Todo bien", alto: "Memoria alta", critico: "Memoria crítica"}[s.nivel];
  const card = (t, v, sub, c = "") => el("div", {class: c}, el("span", {text: t}), el("b", {text: v}), el("span", {text: sub}));
  $("salcards").replaceChildren(
    card("RAM del aplicativo", gb(a.ram_mb), `pico ${gb(a.pico_mb)}`),
    card("RAM de la PC usada", s.sistema_usada_pct + " %", `${gb(a.sistema_libre_mb)} libres de ${gb(a.sistema_total_mb)}`, s.nivel === "bien" ? "" : s.nivel),
    card("Procesador (aplicativo)", a.cpu_pct + " %", `${s.cpus} núcleos · ${s.hilos} hilos`),
    card("Cola de lectura", `${s.hecho} / ${s.total}`, `${s.cola} pendientes · ${s.errores} con error`),
    card("Documentos", String(s.documentos), `${s.lecturas} lecturas guardadas`),
    card("Disco del aplicativo", s.disco_mb.datos + " MB", `outputs: ${s.disco_mb.salidas} MB · encendido ${dur(s.encendido_s)}`));
  spark($("spram"), s.serie.map(m => m.ram_mb)); spark($("spcpu"), s.serie.map(m => m.cpu_pct), 100);
  $("salconsejos").replaceChildren(...(s.consejos.length ? s.consejos : ["Sin alertas."]).map(t => el("li", {text: t})));
  if (!$("tab-salud").hidden) saludT = setTimeout(() => renderSalud().catch(() => {}), 2000);
}
for (const a of document.querySelectorAll("[data-export]")) {
  const x = a.dataset.export;
  if (["xlsx", "csv", "json"].includes(x)) a.addEventListener("click", ev => { ev.preventDefault(); exportar(x).catch(e => toast(e.message)); });
  a.href = `/api/${x.endsWith(".zip") ? x : "export." + x}?t=${encodeURIComponent(TOKEN)}`;
}
$("pkgfull").href = `/api/aprendizaje.zip?t=${encodeURIComponent(TOKEN)}`;
$("pkgrules").href = `/api/aprendizaje.zip?datos=0&t=${encodeURIComponent(TOKEN)}`;
const informe = r => toast(`Aprendizaje sumado: ${r.validaciones} revisiones nuevas (${r.validaciones_existentes} ya estaban), ${r.reglas} reglas` +
  `${r.reglas_rechazadas ? ` (${r.reglas_rechazadas} rechazadas por empeorar lo ya validado)` : ""}, ${r.plantillas} plantillas.`);
$("pkgfile").onchange = guard(async e => { const f = e.target.files[0]; e.target.value = ""; if (!f) return;
  if (!confirm(`Se sumará el aprendizaje de «${f.name}» al de esta carpeta. No se borra nada. ¿Continuar?`)) return;
  informe(await api("aprendizaje_importar", f, true)); await refresh(); });
$("pkgback").onclick = guard(async () => { informe(await api("aprendizaje_respaldo", {})); await refresh(); });
$("fullzip").onclick = e => { if (!confirm("Este zip contiene las facturas completas. Compártelo solo si tu institución lo permite. ¿Descargar?")) e.preventDefault(); };
$("learn").onclick = guard(async () => {
  const r = await api("learn", {});
  toast(r.reglas_nuevas ? `Reglas nuevas: ${r.reglas_nuevas}. Reprocesa los pendientes para aplicarlas.` : "No hay mejoras que superen el control");
  await renderDiagnostics();
});
$("pick").onchange = guard(e => load(e.target.value));
// «‹ ›» recorren la cola de revisión (la más desconfiable primero)
const step = d => { const o = $("pick").options, i = $("pick").selectedIndex + d; if (o[i]) return load(o[i].value); };
$("prev").onclick = guard(() => step(-1));
$("next").onclick = guard(() => step(1));
$("pprev").onclick = guard(() => { if (page > 1) { page--; return showPage(); } });
$("pnext").onclick = guard(() => { if (doc && page < doc.pages) { page++; return showPage(); } });
$("zoom").onclick = () => $("stage").classList.toggle("zoomed");
$("blind").onchange = () => { if (doc) renderFields(); };
$("save").onclick = guard(save);
try { $("reviewer").value = localStorage.getItem("reviewer") || ""; } catch {}
$("reviewer").onchange = e => { try { localStorage.setItem("reviewer", e.target.value); } catch {} };
guard(refresh)();
// Autocomprobación: si llegó hasta aquí, todos los botones quedaron conectados. El vigilante de index.html avisa si no.
window.__listo = ["save", "next", "prev", "additem", "purge", "cmpclose"].every(id => typeof $(id).onclick === "function");
