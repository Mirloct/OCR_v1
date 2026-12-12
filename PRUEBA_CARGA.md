# Prueba de carga: 1000 facturas, Chrome real y mouse

Banco: 1000 documentos (8 facturas de muestra reales, procesadas, clonadas con archivos distintos y resultados copiados; números de factura únicos). Navegador: Chrome con Playwright, movimientos y clics reales del mouse, rueda de desplazamiento, medición de bloqueos de la página (`longtask`), CPU y memoria. Equipo de prueba: 2 núcleos, sin GPU. Scripts en `tools/` (`build1000.py`, `harness.py`).

## Resultado (antes → después)

| Acción (1000 facturas) | Antes | Después |
|---|---|---|
| Elementos en pantalla (tabla de documentos) | 25 202 | 3 607 |
| Tabla visible tras abrir la página | 1,45 s | ≈1,0–1,5 s |
| **Guardar validación y seguir** (mediana) | 1 246 ms | **≈180 ms** (204 ms con OCR corriendo) |
| Marcar una casilla de la lista | 456 ms (bloqueo 234 ms) | 66–82 ms (sin bloqueo) |
| «Seleccionar todos» | 445 ms (bloqueo 229 ms) | 65–82 ms |
| Cambiar de pestaña a Validar | 172 ms | 103–144 ms |
| Desplazar la lista (rueda ×10) | 853 ms | ≈355 ms |
| Abrir siguiente / anterior | 93 / 91 ms | 77–85 / 72–79 ms |
| Filtros y búsqueda | 119 ms (máx 436) | 49–65 ms |
| CPU del servidor y del navegador en reposo | 0 % | 0 % |
| Consulta de avance (`/api/progress`) | 2 ms | 2 ms |
| Estado completo (`/api/state`) | 25 ms, 1 MB | 25–39 ms, 1 MB |
| 25 guardados seguidos | 0 fallos | 0 fallos |

Con el procesamiento en marcha (OCR al 99 % de un núcleo) la página siguió respondiendo: guardar ≈200 ms, sin bloqueos de página.

Peor caso, a pedido (botón «Mostrar todas (1000)»): 430 ms para dibujar, bloqueo de 270 ms, desplazamiento de 1000 filas ≈1 s. Por eso la tabla muestra de a 100.

## Cambios que salieron de la medición

1. **Resumen incremental** (`core.summary`): tras guardar, solo se recalcula la factura tocada (0,01 s en vez de 0,9 s). Los pesos de cada motor dependen de todas las revisiones; se rehacen por completo cada 10 revisiones (o 5 %), cada minuto, o si cambian reglas/motores. Con ≤150 facturas siempre se rehace todo. Entre recálculos solo puede diferir la confianza, de forma mínima. Test que lo comprueba.
2. **Tabla paginada** de 100 en 100 (+ «Mostrar todas») y **selección sin rehacer la tabla**.
3. **Carga de carpetas**: el panel de actividad se pide como máximo cada 0,7 s (305 → 39 peticiones por 300 archivos) y el OCR **arranca mientras se sigue cargando** (lotes de 25). La carga en sí tarda más porque compite por CPU con el OCR, pero el procesamiento empieza antes y el total hasta terminar baja.
4. **Memoria por RUC apagada**: el nombre y la dirección del emisor ya no se reemplazan con lo validado antes para el mismo RUC (te hacía corregir lo que no decía la factura). Se puede encender con `"memoria_por_ruc": true`.

## Hallazgos de arquitectura y red team (pendientes, ordenados por valor)

- **Memoria del servidor**: 251 MB sin OCR → ≈970 MB tras cargar los modelos de imagen (con EasyOCR y docTR serán más). Mantener el equipo con ≥8 GB libres para lotes grandes. Los modelos se cargan una vez y se reutilizan.
- **`/api/state` envía las 1000 filas (≈1 MB)** en cada refresco completo. Hoy cuesta 25–39 ms; con 5 000 facturas conviene paginar en el servidor o enviar solo cambios.
- **Sondeo en vez de eventos**: la página pregunta el avance cada 1,5 s. Es barato (2 ms), pero se puede pasar a eventos del servidor.
- **Un solo procesador de tareas**: el OCR usa un hilo; el tiempo total manda el motor más lento. Procesar dos facturas a la vez en equipos con muchos núcleos reduciría el tiempo, a costa de memoria.
- **Facturas que no cargan**: los XML corruptos o archivos dañados quedan como «error» y siguen contando en la lista; no frenan al resto (probado).
- **Fallo de carga de la página**: vigilante con franja roja y registro (ver `RENDIMIENTO.md`).
- No se encontraron: pérdida de validaciones, errores de la página ni fugas visibles de memoria del navegador (montón de JS 5 → 9 MB tras toda la sesión).
