# Auditoría de rendimiento (lote grande: 150 PDF)

## Qué se encontró
| # | Hallazgo | Efecto con 150 facturas | Corrección |
|---|---|---|---|
| 1 | La página pedía el estado completo cada 1,2 s y el servidor recalculaba votación, confianza y sugerencias de **todas** las facturas en cada consulta, decodificando el texto de cada motor otra vez | El servidor y la página quedaban ocupados casi todo el tiempo y compitiendo con el OCR | Consulta barata de avance (`/api/progress`); la tabla se rehace como mucho cada 8 s y solo si hubo avance; el cálculo se guarda y se comparte entre consultas (se recalcula al cambiar algo; tus acciones se ven al instante) |
| 2 | Cada lectura se decodificaba desde JSON en cada consulta | Decenas de MB de JSON por consulta | Caché de lecturas decodificadas (por factura, motor y fecha) |
| 3 | El procesamiento iba **motor por motor** sobre las 150 facturas | Ninguna factura quedaba completa hasta el final; el PDF se volvía a renderizar una vez por motor (la caché guarda solo 4) | Ahora va **factura por factura** con todos los motores: cada factura queda lista para revisar en cuanto termina y se renderiza una vez. Los modelos de visión pesados siguen agrupados por motor |
| 4 | Cada guardado en la base de datos esperaba un `fsync` completo | Miles de guardados (150 × motores) | Modo WAL con `synchronous=NORMAL` |
| 5 | Las lecturas se guardaban dos veces (copia + corrida) y con sangrías (JSON ~3× más grande) | Mucho disco y CPU de serialización | JSON compacto y un enlace en lugar de la segunda copia; PNG de páginas con compresión rápida |
| 6 | El OCR usaba todos los núcleos al 100 % | El equipo entero se sentía «colgado» | Se deja un núcleo libre (`OMP_NUM_THREADS`, torch) y prioridad de proceso baja; `hilos_ocr` en `config.json` lo ajusta |

## Lo que NO se tocó (y por qué)
- Siguen activos **todos** los motores; no se omite ninguno. El tiempo restante es OCR puro (≈ varios segundos por motor y página en CPU, EasyOCR el más lento), así que 150 facturas siguen tomando decenas de minutos; la diferencia es que la página responde, el avance se ve y las facturas se pueden revisar según terminan.
- Idea no implementada por tu regla de «todos los modelos siempre activos»: omitir los motores de imagen en PDF con texto digital completo (la mayor aceleración posible).

## Modo rápido para PDF digitales (opcional, apagado por defecto)

Los motores de imagen (PP-OCR, PP-OCR realce, EasyOCR, docTR) tardan segundos por página y son lo que más pesa en un lote grande. En un PDF digital el texto nativo ya suele dar todos los campos.

- Se activa con `"modo_rapido_pdf_digital": true` en `config.json`. Por defecto es `false`: todos los modelos leen todos los documentos.
- Con el modo activo, un motor de imagen se omite **solo** si el documento es PDF, el texto nativo ya dio los 6 campos clave (número, RUC emisor, RUC receptor, fecha, moneda, total) y no tiene observaciones.
- Nunca se omite el texto nativo, ni nada en XML/Excel/imágenes, ni en facturas ya revisadas. Si falta un campo clave, los motores de imagen leen como siempre.
- Cada omisión queda en el registro de diagnóstico (`motor_omitido_rapido`). Los modelos siguen activos y disponibles; para leer un documento con todos, desactiva el modo y usa «Reprocesar».

## Tiempo estimado de la ejecución actual

El primer KPI de «Ingesta» (y la barra de avance) muestra el tiempo estimado total de la ejecución en curso, cuánto va y cuánto falta. Se calcula con las tareas pendientes de cada motor × lo que ese motor tarda en tu equipo (medido en esta misma sesión; antes de medir usa valores típicos). Al terminar, el KPI muestra la duración de la última ejecución. Lo cancelado no entra en el promedio.

## «Guardar validación y seguir»

Se probó con 200 facturas (cada guardado < 0,3 s en el servidor). Se hizo más robusto: si falta el revisor, si la factura aún no tiene lectura o si el guardado falla, el motivo queda escrito junto al botón (antes era un aviso de 5 s o no se mostraba nada). La confirmación de «campos críticos vacíos» ya no usa `confirm()` del navegador, que puede bloquearse y dejar el botón sin respuesta: ahora el botón cambia a «Sí, no existen: guardar así».

### Causa real del botón de guardar que no respondía

Desde que se agregó el cuadro «Comparar facturas repetidas», su HTML quedó después de `<script src="/app.js">`. Al iniciar, `app.js` buscaba el botón «Cerrar» de ese cuadro, no lo encontraba y la carga se cortaba con un error: lo que venía después (incluido «Guardar validación y seguir», «Agregar línea», «Limpiar») nunca se conectaba. Ahora todo el HTML va antes del script y hay un test que lo verifica (todos los elementos que usa `app.js` existen, y el script va al final). Se probó en Chrome real con el procesamiento en curso: guardó 6 facturas seguidas y avanzó a la siguiente.

### Diagnóstico final: fallos de carga de la página (no dependen de cuántos archivos haya)

El fallo del botón de guardar no tenía relación con el número de facturas: era un error al iniciar la página que se repetía igual con 1 o con 200. Para que no vuelva a pasar sin que se note:

- `web/vigia.js` (script aparte, que corre aunque `app.js` falle) muestra una **franja roja** arriba si la página no terminó de iniciar y registra el error en `data/logs/app.log` y en el menú de actividad.
- `app.js` se marca como listo (`window.__listo`) solo si todos los botones clave quedaron conectados.
- Tests: todos los elementos que usa `app.js` existen en `index.html`; el script va al final; un Chrome real (si hay) carga la página sin errores y queda lista; un error de la página llega al registro.
- Con 200 facturas, el guardado tardó < 0,3 s en el servidor; la carga masiva afecta la velocidad, no este tipo de fallo.
