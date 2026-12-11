"use strict";
// Todo contenido de documentos se inserta con textContent: nunca como HTML.
const TOKEN = document.querySelector('meta[name=token]').content;
const $ = id => document.getElementById(id);
const el = (tag, props = {}, ...kids) => {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (k === "class") n.className = v; else if (k.startsWith("on")) n.addEventListener(k.slice(2), v);
    else if (k === "text") n.textContent = v; else n.setAttribute(k, v);
  }
  n.append(...kids.filter(k => k !== null && k !== undefined));
  return n;
};
const LEVEL = {xml: "XML", consenso: "consenso", mayoria: "mayoría", unico: "un solo motor", conflicto: "conflicto",
  aritmetica: "elegido por cuadre", memoria: "validado antes (mismo RUC)", no_cuadra: "no cuadra", sin_dato: "sin dato"};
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
  el("thead", {}, el("tr", {}, ...head.map(h => el("th", {text: h})))), el("tbody", {}, ...rows));
const cells = values => values.map(v => v instanceof Node ? el("td", {}, v) : el("td", {text: v ?? "—"}));
const tag = (cls, text, title) => el("span", {class: "tag " + cls, text, ...(title ? {title} : {})});
// Misma factura (RUC + serie-número) en otro archivo: aquí se dice cuál, y cuál es la original
function repeated(x) {
  if (!x.repeated_with) return "—";
  const names = x.repeated_with.join(", ");
  const text = x.is_copy ? `Copia de «${x.repeated_with[0]}»` : `Original · también en: ${names}`;
  return el("span", {title: "Mismo RUC emisor y mismo serie-número en otro archivo. En el Resumen y en los totales solo cuenta la original (la primera que cargaste)."},
    tag(x.is_copy ? "porrevisar" : "", x.is_copy ? "Copia" : "Original"), el("small", {class: "rep", text}));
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

function renderDocs() {
  const d = state.docs;
  const kpi = (v, t) => el("div", {class: "kpi"}, el("b", {text: v}), el("span", {class: "muted", text: t}));
  $("kpis").replaceChildren(kpi(d.length, "archivos"), kpi(d.filter(x => x.status === "validado").length, "revisadas ✓"),
    kpi(d.filter(x => x.status === "pendiente").length, "por revisar"),
    kpi(d.filter(x => x.conflicts).length, "con campos en conflicto"),
    kpi(d.filter(x => x.is_copy).length, "copias de otra factura"),
    kpi(d.filter(x => x.status === "error" || x.status === "fallido").length, "no se pudieron leer"));
  table($("docs"), ["Archivo", "Tipo", "Revisión", "Copia de otra factura", "Lectura", "Serie-número", "RUC emisor", "Emisor", "Fecha", "Moneda", "Total", "Líneas", "Descripción (por línea)", "Alertas"],
    d.map(x => el("tr", {class: "click", onclick: () => x.error ? toast(x.error) : open(x.sha)}, ...cells([
      x.name, x.kind, tag(STATUS[x.status][0], STATUS[x.status][1], STATUS[x.status][2]), repeated(x),
      x.mapping, x.numero, x.ruc_emisor, x.emisor, x.fecha_emision, x.moneda, x.total, x.lineas,
      el("div", {class: "glosa", text: x.descripcion || "—", title: x.descripcion || ""}),
      x.error || [x.conflicts ? "conflictos: " + x.conflicts : "", x.issues ? "observaciones: " + x.issues : "", x.suggestions ? "palabras por revisar: " + x.suggestions : "",
        x.failed ? "motores con fallo: " + x.failed : ""].filter(Boolean).join(" · ") || "—"]))));
  const sel = $("pick");
  sel.replaceChildren(...d.filter(x => !x.error).map(x => el("option", {value: x.sha, text: `${x.status === "validado" ? "✓ " : ""}${x.name}`})));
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

async function refresh() {
  state = await api("state");
  renderEngines(); renderDocs(); renderModels();
  const p = state.progress, running = p.done < p.total;
  $("progress").hidden = !running;
  $("bar").style.width = (p.total ? 100 * p.done / p.total : 0) + "%";
  $("ptext").textContent = `${p.done}/${p.total} · ${p.current}`;
  if (running) { busy = true; setTimeout(() => refresh().catch(e => toast(e.message)), 1200); }
  else if (busy) {
    busy = false;
    toast(p.errors ? `Terminado. ${p.errors} lecturas fallaron en algún motor (los demás sí leyeron). Abre la factura en «Validar» para ver cuál y por qué.` : "Procesamiento terminado");
    if (doc && !touched) await load(doc.sha);
  }
}

async function upload(list) {
  const files = [...list].filter(f => !f.name.startsWith("."));
  const shas = [];
  let bad = 0, known = 0;
  for (const [i, f] of files.entries()) {
    toast(`Cargando ${i + 1}/${files.length}: ${f.name}`);
    try {
      const r = await api("upload?name=" + encodeURIComponent(f.name), f, true);
      for (const a of r.added) { if (a.error) bad++; else { shas.push(a.sha); if (a.duplicate) known++; } }
    } catch (e) { bad++; toast(`${f.name}: ${e.message}`); }
  }
  if ($("auto").checked && shas.length) await api("process", {shas});
  toast(`${shas.length - known} nuevos${known ? `, ${known} ya cargados antes (no se repite lo que está al día)` : ""}${bad ? `, ${bad} con error` : ""}`);
  await refresh();
}

function tab(name) {
  for (const b of document.querySelectorAll("nav button")) b.classList.toggle("on", b.dataset.tab === name);
  for (const s of document.querySelectorAll("main > section")) s.hidden = s.id !== "tab-" + name;
  if (name === "diagnostico") guard(renderDiagnostics)();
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
  table($("rules"), ["Campo", "Etiqueta", "Docs corregidos", "Fecha", ""], d.reglas.reglas.map(r =>
    el("tr", {}, ...cells([NAME[r.campo], r.etiqueta, r.documentos_corregidos, r.fecha,
      el("button", {class: "btn danger", type: "button", text: "Quitar", onclick: guard(async () => {
        await api("forget_rule", {patron: r.patron, campo: r.campo}); await renderDiagnostics();
      })})]))));
}
async function open(sha) { tab_silent(); await load(sha); }
function tab_silent() {
  for (const b of document.querySelectorAll("nav button")) b.classList.toggle("on", b.dataset.tab === "revision");
  for (const s of document.querySelectorAll("main > section")) s.hidden = s.id !== "tab-revision";
}

async function load(sha) {
  doc = await api("doc/" + sha);
  page = 1; touched = false;
  $("pick").value = sha; $("saved").textContent = ""; $("note").value = doc.validation?.note || "";
  showPage(); renderFields();
}

async function showPage() {
  $("hl").style.display = "none";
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
      const row = el("div", {class: "sug"}, el("span", {text: `${where[s.campo]}${s.linea !== undefined ? " línea " + (s.linea + 1) : ""}: «${s.texto}» → «${s.sugerencia}»  (${s.motivo})`}));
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
    return el("tr", {}, el("td", {class: "name", text: NAME[f] + (state.critical.includes(f) ? " *" : "")},
      blind ? null : tag(ens.level, LEVEL[ens.level])), el("td", {}, input, el("div", {class: "cands"}, ...buttons)));
  });
  table($("fields"), ["Campo (* crítico)", "Valor final y propuestas por motor"], rows);
  table($("items"), ["Cant.", "Unidad", "Descripción (tal cual la factura)", "V. unitario", "Importe"],
    [...doc.items.map((i, n) => el("tr", {}, ...cells([i.cantidad, i.unidad,
        el("textarea", {class: "glosa", "data-item": n, text: i.descripcion || ""}), i.valor_unitario, i.importe]))),
     ...doc.cuotas.map(c => el("tr", {}, ...cells(["Cuota " + c.numero, "", "vence " + c.fecha, "", c.importe])))]);
  for (const a of document.querySelectorAll("#items textarea")) a.addEventListener("input", () => { touched = true; });
  renderSuggestions();
  const t = $("tpick");
  t.replaceChildren(...engines.map(e => el("option", {value: e, text: `${label(e)} · ${doc.results[e].seconds}s`})));
  const showT = () => $("transcript").textContent = [...doc.results[t.value].notes, "", doc.results[t.value].text].join("\n");
  t.onchange = showT; showT();
}

async function save() {
  if (!doc || !Object.keys(doc.results).length) return;
  if (!$("reviewer").value.trim()) { toast("Escribe tu nombre en «Revisor»"); $("reviewer").focus(); return; }
  const truth = {}, chosen = {};
  for (const i of document.querySelectorAll("#fields input[data-field]")) {
    truth[i.dataset.field] = i.value.trim() || null;
    if (i.dataset.engine) chosen[i.dataset.field] = i.dataset.engine;
  }
  const empty = state.critical.filter(f => !truth[f]);
  if (empty.length && !confirm(`Campos críticos vacíos: ${empty.map(f => NAME[f]).join(", ")}.\n¿Confirmas que no existen en el documento?`)) return;
  const items = doc.items.map((i, n) => ({...i, descripcion: document.querySelector(`#items textarea[data-item="${n}"]`)?.value ?? i.descripcion}));
  await api("validate", {sha: doc.sha, truth, chosen, items, reviewer: $("reviewer").value.trim(), note: $("note").value});
  touched = false;
  await refresh();
  const next = state.docs.find(d => d.status === "pendiente");
  toast("Validación guardada" + (next ? "" : ". No quedan pendientes."));
  await load(next ? next.sha : doc.sha);
}

const guard = fn => (...a) => Promise.resolve(fn(...a)).catch(e => toast(e.message));
for (const b of document.querySelectorAll("nav button")) b.onclick = () => tab(b.dataset.tab);
for (const id of ["files", "folder"]) $(id).onchange = guard(async e => { await upload(e.target.files); e.target.value = ""; });
const drop = $("drop");
drop.ondragover = e => { e.preventDefault(); drop.classList.add("over"); };
drop.ondragleave = () => drop.classList.remove("over");
drop.ondrop = guard(async e => { e.preventDefault(); drop.classList.remove("over"); await upload(e.dataTransfer.files); });
window.addEventListener("dragover", e => e.preventDefault());
window.addEventListener("drop", e => e.preventDefault());
$("run").onclick = guard(async () => {
  const r = await api("process", {force: $("force").checked});
  toast(r.queued ? `${r.queued} tareas en cola` : "No hay nada pendiente"); await refresh();
});
$("cancel").onclick = guard(async () => { await api("cancel", {}); toast("Cancelando: termina la tarea en curso"); });
$("rerun").onclick = guard(async () => { await api("process", {shas: [doc.sha], force: true}); touched = false; await refresh(); });
$("remove").onclick = guard(async () => {
  if (!confirm(`¿Quitar «${doc.name}» de la lista? Su validación y lo aprendido se conservan.`)) return;
  await api("delete", {sha: doc.sha}); doc = null; await refresh(); tab("ingesta");
});
$("purge").onclick = guard(async () => {
  const a = state.aprendizaje || {facturas_validadas: 0, reglas: 0};
  if (!confirm("Se vaciará la lista de facturas, sus archivos y sus resultados.\n\nSe CONSERVA lo aprendido: " +
      `${a.facturas_validadas} facturas validadas y ${a.reglas} reglas. ¿Continuar?`)) return;
  await api("delete", {all: true}); doc = null; await refresh();
});
$("resetlearn").onclick = guard(async () => {
  const a = state.aprendizaje || {facturas_validadas: 0, reglas: 0};
  if (!confirm(`Se borrará TODO, incluido lo aprendido (${a.facturas_validadas} facturas validadas y ${a.reglas} reglas). No se puede deshacer. ¿Continuar?`)) return;
  if (prompt("Para confirmar escribe: REINICIAR") !== "REINICIAR") return;
  await api("delete", {all: true, learning: true}); doc = null; await refresh();
});
for (const a of document.querySelectorAll("[data-export]")) {
  const x = a.dataset.export;
  a.href = `/api/${x.endsWith(".zip") ? x : "export." + x}?t=${encodeURIComponent(TOKEN)}`;
}
$("fullzip").onclick = e => { if (!confirm("Este zip contiene las facturas completas. Compártelo solo si tu institución lo permite. ¿Descargar?")) e.preventDefault(); };
$("learn").onclick = guard(async () => {
  const r = await api("learn", {});
  toast(r.reglas_nuevas ? `Reglas nuevas: ${r.reglas_nuevas}. Reprocesa los pendientes para aplicarlas.` : "No hay mejoras que superen el control");
  await renderDiagnostics();
});
$("pick").onchange = guard(e => load(e.target.value));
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
