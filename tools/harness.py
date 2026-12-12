import time, json, sys, os, psutil, statistics, re
from playwright.sync_api import sync_playwright
URL = "http://127.0.0.1:8802/"
srvp = psutil.Process(int(open("/tmp/serve.pid").read()))
out = {}
def srv_cpu(sec):  # % de un núcleo del servidor en una ventana
    srvp.cpu_percent(None); time.sleep(sec); return srvp.cpu_percent(None)
with sync_playwright() as p:
    b = p.chromium.launch(executable_path="/usr/bin/google-chrome", args=["--no-sandbox"])
    pg = b.new_page(viewport={"width": 1500, "height": 950})
    errs = []; pg.on("pageerror", lambda e: errs.append(str(e)))
    cdp = pg.context.new_cdp_session(pg); cdp.send("Performance.enable")
    def metrics():
        return {m["name"]: m["value"] for m in cdp.send("Performance.getMetrics")["metrics"]}
    pg.add_init_script("""window.__lt=[];new PerformanceObserver(l=>{for(const e of l.getEntries())window.__lt.push(e.duration)}).observe({entryTypes:['longtask']});""")
    api = {}
    pg.on("response", lambda r: api.setdefault(r.url.split("/api/")[-1].split("?")[0].split("/")[0] if "/api/" in r.url else None, []).append((r.request.timing.get("responseEnd", 0), len(r.body()) if r.status == 200 and "/api/state" in r.url else 0)))
    t0 = time.time(); m0 = metrics()
    pg.goto(URL); pg.wait_for_function("window.__listo === true", timeout=120000)
    out["carga_hasta_lista_s"] = round(time.time() - t0, 2)
    pg.wait_for_selector("#docs tr", timeout=120000); out["tabla_visible_s"] = round(time.time() - t0, 2)
    time.sleep(1)
    m1 = metrics()
    out["dom_nodos"] = pg.evaluate("document.getElementsByTagName('*').length")
    out["filas_tabla"] = pg.locator("#docs tr").count()
    out["heap_mb"] = round(m1["JSHeapUsedSize"] / 1e6, 1)
    out["script_s_carga"] = round(m1["ScriptDuration"] - m0["ScriptDuration"], 2); out["layout_s_carga"] = round(m1["LayoutDuration"] - m0["LayoutDuration"], 2)
    out["longtasks_carga_ms"] = sorted([round(x) for x in pg.evaluate("window.__lt")], reverse=True)[:6]
    # estado ocioso: CPU del servidor y del navegador
    mb = metrics(); pg.evaluate("window.__lt=[]"); cpu = srv_cpu(10); ma = metrics()
    out["ocioso_cpu_servidor_pct"] = cpu
    out["ocioso_cpu_navegador_pct"] = round(100 * (ma["TaskDuration"] - mb["TaskDuration"]) / 10, 1)
    if os.environ.get("PROC"):
        tok0 = pg.evaluate("document.querySelector('meta[name=token]').content")
        st = json.loads(pg.request.get(URL + "api/state", headers={"X-Token": tok0}).body())
        shas = [d["sha"] for d in st["docs"] if d["status"] == "pendiente" and d["kind"] in ("pdf", "png", "jpg")][:40]
        r = pg.request.post(URL + "api/process", headers={"X-Token": tok0}, data=json.dumps({"shas": shas, "force": True})); out["proceso_lanzado"] = r.text()[:60]
        time.sleep(3); out["cpu_servidor_procesando_pct"] = srv_cpu(8)
    # acciones con mouse real
    def accion(nombre, fn, espera=None, reps=1):
        ts = []
        for _ in range(reps):
            pg.evaluate("window.__lt=[]"); t = time.perf_counter(); fn()
            if espera: pg.wait_for_function(espera, timeout=60000)
            pg.evaluate("new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))")
            ts.append((time.perf_counter() - t) * 1000)
        lt = pg.evaluate("window.__lt")
        out.setdefault("acciones_ms", {})[nombre] = {"mediana": round(statistics.median(ts)), "max": round(max(ts)), "longtask_max": round(max(lt)) if lt else 0}
    def click(sel, nth=0):
        loc = pg.locator(sel).nth(nth); loc.scroll_into_view_if_needed(); bx = loc.bounding_box(); pg.mouse.click(bx["x"] + bx["width"] / 2, bx["y"] + bx["height"] / 2)
    accion("scroll_tabla (rueda x10)", lambda: [ (pg.mouse.move(700, 600), pg.mouse.wheel(0, 900)) for _ in range(10)])
    accion("click casilla fila", lambda: click("#docs tbody tr input[type=checkbox]", 5), reps=5)
    accion("seleccionar todos (casilla cabecera)", lambda: click("#docs thead input[type=checkbox]") if pg.locator("#docs thead input").count() else click("#docs th input[type=checkbox]"), reps=2)
    pg.evaluate("window.scrollTo(0,0)")
    accion("click pestaña Validar", lambda: click("button[data-tab=revision]"), espera="document.querySelector('#tab-revision') && !document.querySelector('#tab-revision').hidden")
    pg.fill("#reviewer", "Marc")
    accion("abrir siguiente (›)", lambda: click("#next"), reps=10)
    accion("abrir anterior (‹)", lambda: click("#prev"), reps=10)
    pg.wait_for_function("document.querySelector('#fields input')", timeout=30000)
    # guardar con mouse, 25 veces
    ts = []; fallos = 0
    for k in range(25):
        antes = pg.input_value("#pick"); pg.evaluate("window.__lt=[]"); t = time.perf_counter(); click("#save")
        try:
            pg.wait_for_function("(a)=>document.getElementById('pick').value!==a", arg=antes, timeout=8000)
            if "Sí, no existen" in pg.inner_text("#save"): raise Exception()
        except Exception:
            if "Sí, no existen" in pg.inner_text("#save"):
                click("#save"); 
                try: pg.wait_for_function("(a)=>document.getElementById('pick').value!==a", arg=antes, timeout=8000)
                except Exception: fallos += 1
            else: fallos += 1
        ts.append((time.perf_counter() - t) * 1000)
    out["guardar_ms"] = {"mediana": round(statistics.median(ts)), "p95": round(sorted(ts)[int(len(ts) * .95) - 1]), "max": round(max(ts)), "fallos": fallos}
    out["longtask_en_guardar_ms"] = round(max(pg.evaluate("window.__lt") or [0]))
    click("button[data-tab=ingesta]"); time.sleep(0.6)
    if pg.locator("button:has-text('Mostrar todas')").count():
        accion("Mostrar todas (1000 filas)", lambda: click("button:has-text('Mostrar todas')"), espera="document.querySelectorAll('#docs tbody tr').length>900")
        accion("scroll con 1000 filas (rueda x10)", lambda: [(pg.mouse.move(700, 600), pg.mouse.wheel(0, 1200)) for _ in range(10)])
        accion("casilla con 1000 filas", lambda: click("#docs tbody tr input[type=checkbox]", 3), reps=3)
    # filtros y volver a la lista
    click("button[data-tab=ingesta]"); time.sleep(0.5)
    chips = pg.locator("#filtros input[type=checkbox], #filtros label")
    out["chips_filtro"] = chips.count()
    if chips.count(): accion("click filtro", lambda: chips.nth(1).click(), reps=3)
    accion("buscar por nombre (teclear)", lambda: (pg.fill("#filtros input[type=search], #filtros input[type=text]", "f05") if pg.locator("#filtros input[type=search], #filtros input[type=text]").count() else None), reps=1)
    # CPU y memoria al final
    m2 = metrics(); out["heap_final_mb"] = round(m2["JSHeapUsedSize"] / 1e6, 1); out["dom_final"] = pg.evaluate("document.getElementsByTagName('*').length")
    out["servidor_rss_mb"] = round(srvp.memory_info().rss / 1e6); out["servidor_hilos"] = srvp.num_threads()
    # API directa
    tok = pg.evaluate("document.querySelector('meta[name=token]').content")
    for ep in ("state", "progress"):
        ts = []
        for _ in range(5):
            t = time.perf_counter(); r = pg.request.get(URL + "api/" + ep, headers={"X-Token": tok}); body = r.body(); ts.append((time.perf_counter() - t) * 1000)
        out[f"api_{ep}"] = {"ms_mediana": round(statistics.median(ts)), "kb": round(len(body) / 1024)}
    out["errores_pagina"] = errs[:5]
    pg.screenshot(path="/tmp/final.png")
    b.close()
print(json.dumps(out, indent=1, ensure_ascii=False))
