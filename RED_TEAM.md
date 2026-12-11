# Red team de lo desarrollado en Codex (v08), investigación y arquitectura

Fecha: 2026-12-07. «Ejecutado» = reproducido corriendo el código; «lectura» = deducido del código.

## Fallos que bloquean (ejecutado)
1. La plantilla HTML de validación tiene un `SyntaxError` de JavaScript (salto de línea literal dentro de `join('…')`; `node --check` falla): el script de la página no corre.
2. `HUMAN_REVIEW_HTML` no se asigna en ninguna celda del cuaderno: `NameError` en la celda 34 con la configuración por defecto, antes de generar el Excel.
3. El perfil `PADDLE_CPU` hace una transición no declarada (`BASE_READY -> PADDLE_CPU_ROUTE`) y tumba todo el lote.

El cuaderno no trae ninguna salida ejecutada; el handover solo revisó sintaxis.

## Extracción (ejecutado sobre una factura sintética tipo SUNAT; sin Tesseract en español)
- PNG: solo salieron número, forma de pago, IGV y total. Sin RUC, fecha, moneda, emisor, receptor, subtotal ni ítems.
- XML ISO-8859-1: `UnicodeDecodeError`. Sin soporte para .xlsx ni .zip.
- Un PNG renombrado a .jpg se rechaza; una imagen de 3508×4961 se rechaza por tamaño.
- No interpreta `1.180,00`, `S/ 1,180.00` ni `12-11-2026`.

## Diseño (lectura)
Un challenger por corrida con servidor manual; sin votación; las decisiones humanas se exportan pero no se reimportan ni eligen modelo; rutas `/content/` de Colab; un JSON con ``` hace fallar el documento; 768 tokens pueden truncar; PyMuPDF es AGPL (revisar licencia en una empresa regulada).

## Qué se conservó
Evidencia por campo, dígito verificador de RUC, defusedxml, rutas UBL, controles aritméticos, deduplicación, protección contra fórmulas en Excel, solo loopback, decisiones humanas separadas de las predicciones, sin autoaprobación.

## Investigación de modelos locales
- PP-OCRv6 small vía RapidOCR/ONNX: motor base en CPU; los pesos vienen en el paquete. https://arxiv.org/pdf/2606.13108 · https://rapidai.github.io/RapidOCRDocs/main/model_list/
- GLM-OCR y DeepSeek-OCR en Ollama: https://registry.ollama.ai/library/glm-ocr · https://registry.ollama.ai/library/deepseek-ocr
- llama.cpp con modelos OCR: https://huggingface.co/blog/ggml-org/using-ocr-models-with-llama-cpp
- PaddleOCR-VL (existe 1.8, con CPU x64): https://www.paddleocr.ai/latest/en/version3.x/pipeline_usage/PaddleOCR-VL.html
- Salidas estructuradas: https://docs.ollama.com/capabilities/structured-outputs
- Rankings de terceros (OmniDocBench) no miden facturas peruanas: decide con tus validaciones.
- SUNAT UBL: https://ww3.sunat.gob.pe/legislacion/superin/2018/anexoA-113-2018.pdf

## Arquitectura
    archivo → ingest (tipo por contenido, ZIP/eml) → motores (XML, tabla, texto nativo, OCR, VLM)
            → reglas peruanas → comité (voto ponderado + cuadre) → web de validación
            → SQLite → ranking, pesos y champion → Excel / CSV / JSON
Un solo hilo de trabajo (un modelo a la vez, para 16 GB de RAM). Servidor de la biblioteca estándar, sin servicios externos.

Módulos: `app/ingest.py`, `extract.py`, `engines.py`, `ensemble.py`, `core.py`, `export.py`, `server.py`; `web/`; `tests/`.

## Red team de esta versión (riesgos abiertos)
- **Solo se probó con facturas sintéticas.** El 100 % en ellas no predice la exactitud real; los diseños reales (logos, sellos, varias columnas, fotos) fallarán más en reglas de emisor, dirección e ítems.
- Los modelos de visión se probaron contra un simulador de la API de Ollama, no con un modelo real.
- Los ítems se toman de un solo motor; no se votan ni se validan fila por fila.
- Una factura por archivo: un PDF con varias facturas se lee como una.
- Con pocos motores el «consenso» es débil: motores distintos pueden equivocarse igual en una mala imagen.
- Páginas giradas: se corrigen para OCR, pero sin resaltado de evidencia; los VLM reciben la imagen sin girar.
- Un PDF digital puede traer texto distinto del que se ve (manipulación): el OCR sirve de contraste; revisa los conflictos.
- El ranking compara motores que cubren al menos el 80 % de los documentos del más usado, no exactamente el mismo conjunto.

- Las reglas aprendidas se aceptan midiendo sobre los mismos documentos que las originaron: «sin regresiones» no garantiza que sirvan en facturas nuevas. Revísalas en la pestaña 4.
- El paquete anónimo enmascara el texto, pero conserva disposición, formas de los valores y métricas: revísalo antes de compartirlo.

## Siguiente paso propuesto
Piloto con 30–50 facturas reales y variadas, revisión ciega en una parte, y ajustar reglas según los fallos antes de sumar modelos más pesados.

## Red team de la actualización 2026-12-09 (estados, descripción literal, resumen)
Ejecutado con pruebas automáticas (`tests/test_app.py`):
- **Descripción**: antes, «SERVICIO DE …» perdía la palabra SERVICIO porque se tomaba como unidad. Ahora la unidad solo se separa si la tabla tiene columna de unidad (o un código claro: UNIDAD, NIU, ZZ, KG), y los renglones de continuación se conservan como renglones.
- **Inyección**: descripciones como `=cmd|…`, `+1+1`, `@SUM(1)`, `-2+3` o `<script>` se exportan como texto (xlsx con tipo texto, CSV con apóstrofo) y en la web se muestran con `textContent`.
- **Entradas inválidas** en `items` (no lista, elementos no diccionario, más de 500, texto de más de 5000 caracteres) se rechazan sin guardar nada; no se recorta en silencio.
- **Resumen**: una copia no se suma dos veces; soles y dólares no se mezclan; sin datos no falla; el JSON no admite `NaN`.
- `/api/stats` exige el token, igual que el resto.
Riesgos abiertos:
- La descripción viene de **un solo motor OCR** (docTR se usa solo si es el único, porque no lee tildes). Un OCR puede confundir caracteres; la corrección humana es la garantía.
- Las copias se detectan por RUC emisor + serie-número leídos: si el OCR lee mal uno de los dos, la copia no se detecta (y se cuenta doble). Los campos críticos con conflicto aparecen en «Por revisar».
- El ranking de emisores agrupa por RUC; si el OCR lee mal un RUC, el emisor se parte en dos filas.
- No se probó con facturas reales de tu organización: la lectura de la columna de unidad depende de que el encabezado se lea bien.
- Los documentos ya leídos quedan «desactualizados» (cambió el código de lectura): «Procesar pendientes» los relee; lo ya revisado no se toca.

## Red team: descripciones en Excel y CSV (2026-12-11)

| Ataque / caso | Resultado antes | Ahora |
|---|---|---|
| Saltos de línea `\r\n`, `\r`, NEL, U+2028/2029 dentro de la descripción | Se escribían mezclados (`\r` suelto en la celda) | Se unifican a `\n`; la celda muestra las líneas y la fila no se parte |
| Texto que empieza con `=`, `+`, `-`, `@` (o una línea interna que empieza así) | Excel: se guardaba como texto; CSV: se neutralizaba con `'` | Igual, y se verifica en todas las hojas: ninguna celda es fórmula |
| Celdas vacías en el CSV | Una descripción vacía salía como `'` (error) | Salen vacías |
| Caracteres de control, NUL, ESC, U+FFFE/FFFF | `\x00-\x1f` se quitaban; U+FFFE/FFFF podían corromper el archivo | También se quitan |
| Descripción de varias líneas de detalle > 32 000 caracteres | Se cortaba **en silencio** a 32 000 | Se corta con aviso «texto cortado por el límite de Excel»; la hoja «Detalle» trae cada línea completa |
| Emoji, tildes, comillas, comas y `;` | Correcto | Correcto (el CSV usa comillas y no crea filas nuevas) |
| Líneas sin descripción pero con importe | Se conservan | Se conservan; las líneas totalmente vacías no se guardan |
| Pantalla: descripciones multilínea en el listado | Los saltos se colapsaban | Se muestran como líneas |

Cómo se guarda: hoja «Facturas» → una celda `descripcion` por factura (una sola descripción tal cual, o varias numeradas `1) …`, `2) …` una por línea de detalle); hoja «Detalle» → una fila por línea con su descripción completa; CSV → la misma celda `descripcion` entre comillas.

## Registro de actividad
- Texto saneado (sin saltos ni caracteres de control, máx. 300), tipos en lista blanca, endpoint exige token, el registro sobrevive a limpiezas y reinicios; fallos del registro nunca frenan una carga.
