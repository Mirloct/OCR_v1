# Diagnóstico del aplicativo y propuestas de mejora

Fecha: 2026-12-13. Alcance: estructura del código, flujo de aprendizaje y reprocesamiento, literatura y buenas prácticas, propuestas priorizadas y guía de tuning.
Nota de método: la literatura se revisó por resúmenes y extractos de búsqueda, no leyendo cada paper completo; las cifras de los papers deben verificarse en la fuente antes de citarlas en un documento formal.

## 1. Estructura actual

| Módulo | Líneas | Responsabilidad |
|---|---:|---|
| `app/core.py` | 1048 (61 métodos) | cola de procesamiento, almacenamiento SQLite, resumen incremental, validación, plantillas, errores señalados, ETA |
| `app/diagnostics.py` | 639 | reglas aprendidas, historial, registro de eventos, copias para RCA |
| `app/extract.py` | 620 | extracción por texto/etiquetas, normalización, validaciones de coherencia |
| `app/engines.py` | 547 | motores: xml_ubl, tabla, texto_nativo, ppocr_v6(+realce), easyocr, doctr |
| `app/confianza.py` | 359 | confianza por campo y por factura |
| `app/ingest.py` | 344 | lectura de PDF/imagen/XML/Excel, render de páginas |
| `app/server.py` | 325 | API HTTP local y archivos estáticos |
| `app/conocimiento.py` | 302 | correcciones, paquete portable de aprendizaje |
| `app/ensemble.py` | 219 | votación por campo, ranking, champion |
| `web/app.js` | 780 | interfaz |
| `tests/test_app.py` | ~1350 | 68 pruebas |

Fortalezas: comité de motores con votación ponderada por campo y por familia; trazabilidad (copias, eventos, historial de reglas); aprendizaje que no depende de reentrenar redes; privacidad local; pruebas de regresión incluyendo navegador real; guardas aritméticas y de sentido (RUC, subtotal+IGV, emisor≠dirección).

Debilidades estructurales:
1. `core.py` es una clase «dios» (61 métodos) que mezcla cola, persistencia, aprendizaje, resumen y plantillas. Es el principal riesgo de mantenimiento.
2. La confianza es heurística (pesos y penalizaciones fijos), no está calibrada contra los errores reales que ya tienes validados.
3. No hay un conjunto de oro ni una evaluación con retención: no se puede medir si lo aprendido mejora o empeora.
4. El aprendizaje de columnas de la tabla por plantilla no existe (la zona de celda no se guarda como plantilla).
5. `/api/state` envía todas las filas (≈1 MB con 1000 facturas); la pestaña de facturas depende de ello.

## 2. ¿El reprocesamiento considera lo aprendido? (verificado en el código)

| Lo aprendido | Dónde se aplica | ¿Entra al reprocesar? |
|---|---|---|
| Reglas de etiqueta (`reglas_aprendidas.json`) | al **leer** (`ACTIVE_RULES`) | Sí. Están en la huella de versión: si cambian, lo pendiente queda «desactualizado». |
| Códigos de producto confirmados | al **leer** (`KNOWN_CODES`) | **Hueco corregido hoy**: no estaban en la huella, así que aprender un código nuevo no marcaba nada como desactualizado. Ahora sí. |
| Pesos de motor y campo (Beta / Wilson) | al **votar**, cada vez que se abre una factura | Sí, inmediato y sin reprocesar. En el resumen incremental (>150 facturas) los pesos se refrescan cada ≥10 validaciones o 60 s. |
| Pares de palabras corregidas y vocabulario | sugerencias al abrir | Se muestran como sugerencia; **no se aplican solos**. |
| Plantillas y zonas por emisor | confianza y sugerencias al abrir | Sí (reconocimiento + efecto en confianza + recálculo de pendientes del mismo emisor). No alteran la lectura. |
| Errores señalados (⚑) | tasa por campo → baja la confianza | Sí, al abrir. |
| Memoria por RUC (valores de otra factura) | votación | Apagada por defecto, a pedido tuyo. |
| Facturas ya validadas | protegidas del reproceso general | Correcto: son la base del aprendizaje. Consecuencia: **sus lecturas quedan congeladas** y no se vuelven a medir con motores o reglas nuevos. |

Conclusión: lo que se aplica al votar o al abrir siempre está al día; lo que se aplica al leer exige reprocesar, y ahora ambas reglas y códigos disparan «desactualizado». Lo que falta es medir el efecto (sección 4, P0).

## 3. Qué dice la literatura (resumen útil para este aplicativo)

- **Conjuntos de motores.** Combinar varios OCR reduce el error por encima del mejor individual: la reducción de WER reportada va de 7,4 % a 28,6 % según corpus ([BYU](https://scholarsarchive.byu.edu/etd/4024)); el error baja al añadir modelos distintos aunque el añadido sea peor ([Statistical Learning for OCR Text Correction](https://arxiv.org/pdf/1611.06950)). La votación por palabra tipo ROVER se extendió con verificación léxica para combinar cientos de reconocedores ([LV-ROVER](https://arxiv.org/pdf/1707.07432)). Advertencia: ROVER falla con salidas abiertas no alineadas de VLM ([Consensus Entropy](https://arxiv.org/pdf/2504.11101)); y el beneficio exige errores poco correlacionados ([guía práctica](https://arxiv.org/pdf/2204.00052)), que es la razón de votar por familia, como ya haces.
- **Confianza calibrada y revisión selectiva.** Para documentos financieros, una puerta conforme acepta un campo solo si su probabilidad supera un umbral elegido en un conjunto de calibración para acotar el riesgo de error entre lo aceptado ([arXiv 2609.20110](https://arxiv.org/pdf/2609.20110)). Sin calibración la mejora de derivar a humanos es marginal ([arXiv 2302.09324](https://arxiv.org/pdf/2302.09324)). Dos umbrales (aceptar / rechazar / revisar entre ambos) con costo explícito de revisión es el marco habitual ([arXiv 2601.05974](https://arxiv.org/pdf/2601.05974)). Una implementación industrial reporta cerca de 50 % menos de carga de revisión con ruteo por confianza y anclaje ([Microsoft](https://devblogs.microsoft.com/foundry/content-understanding-confidence-grounding-hitl/)), pero es un caso del proveedor, no un benchmark independiente.
- **Plantillas y proveedores de cola larga.** La población de facturas está sesgada hacia pocos proveedores, y los modelos de extracción pierden mucho con diseños nuevos ([Krieger et al.](https://pubdata.leuphana.de/server/api/core/bitstreams/ab2d5adc-2a2b-4659-a685-957b3c23dfc5/content)); un parser basado en un modelo de layout falló con plantillas raras ([arXiv 2411.14957](https://arxiv.org/pdf/2411.14957)); los benchmarks piden evaluar con plantillas no vistas ([VRDU](https://arxiv.org/pdf/2211.15421)). Existen enfoques que generan plantillas por proveedor y las refinan con la retroalimentación del usuario ([US 12626527](https://image-ppubs.uspto.gov/dirsearch-public/print/downloadPdf/12626527)), que es lo que hace tu aprendizaje de zonas.
- **LLM/visión frente a OCR+reglas.** Hay benchmarks de facturas con LLM multimodales ([arXiv 2509.04469](https://arxiv.org/pdf/2509.04469)) y trabajos donde pasar de cero a pocos ejemplos sube de 78–83 % a 96–97 % de F1 y generaliza entre plantillas ([arXiv 2604.25927](https://arxiv.org/pdf/2604.25927)). Tu restricción actual es solo Python local y sin Ollama, por lo que esto queda como opción futura, no como recomendación inmediata.
- **Evaluación.** Se recomienda estratificar el desempeño por condición del documento (digital vs escaneado, inclinación, ruido, sellos, proveedores no vistos) ([arXiv 2510.15727](https://arxiv.org/html/2510.15727v1)).
- **Preprocesamiento.** Referencias prácticas: 300 DPI como resolución objetivo y binarización adaptativa como paso con mayor efecto ([guía](https://medium.com/%40Tech4Humans/image-pre-processing-techniques-for-ocr-d231586c1230)); la precisión cae fuerte por debajo de ~150 DPI ([LlamaIndex](https://www.llamaindex.ai/glossary/low-resolution-image-ocr), cifras indicativas de un blog, no de un estudio).
- **Tablas.** El Table Transformer separa detección, estructura (filas/columnas/celdas) y análisis funcional, y necesita el texto de un OCR aparte ([PubTables-1M](https://arxiv.org/pdf/2110.00061), [repositorio](https://github.com/microsoft/table-transformer/blob/main/README.md)); sus pesos están entrenados sobre tablas científicas y financieras, no sobre facturas peruanas.

## 4. Propuestas priorizadas

**P0 — medir antes de optimizar**
1. **Conjunto de oro y retención temporal.** Con las facturas validadas, congelar un subconjunto (p. ej. 30 % más reciente) que nunca entra al aprendizaje; reportar exactitud por campo, tasa de «pasa sin tocar» y tiempo de revisión con intervalos de Wilson. Así se prueba si una regla, un motor o un cambio de pesos mejora de verdad.
2. **Reevaluación en sandbox.** Un botón «Re-medir con la versión actual» que relee las validadas en una copia y compara con su valor final, sin tocar la base. Cierra el hueco de lecturas congeladas.
3. **KPI de aprendizaje:** correcciones por factura en el tiempo (debe bajar), tasa de campos críticos correctos sin edición, segundos de revisión por factura.

**P1 — mayor retorno esperado**
4. **Calibrar la confianza** (regresión isotónica o de Platt por campo sobre las validadas) y fijar el umbral por riesgo aceptado (p. ej. ≤1 % de error entre lo aceptado), con dos umbrales: auto-aceptar / revisar / revisar con prioridad. Hoy la confianza es heurística.
5. **Votación a nivel de carácter para campos cortos** (RUC, número, importes) con verificación léxica/aritmética, en vez de elegir un valor completo entero; la guarda aritmética ya existe y es el verificador natural.
6. **Calidad de imagen por documento** (resolución efectiva, contraste, inclinación) como señal: elegir motores y bajar la confianza de lo leído en imágenes malas; registrar la calidad para estratificar métricas.
7. **Aplicar solos los pares de corrección de alta confianza** (mismo error corregido ≥3 veces por distintos revisores/facturas), con registro y reversión; hoy solo se sugieren.
8. **Plantillas de columnas de la tabla:** guardar la zona de celda como plantilla por emisor y diseño, y extender el reconocimiento de plantilla a la estructura de la tabla.

**P2 — estructura y escalabilidad**
9. **Dividir `core.py`** en cola/ejecución, almacenamiento, aprendizaje, resumen y plantillas; tipar los eventos (`correcciones.jsonl`) con esquema versionado.
10. **`/api/state` incremental** (solo filas cambiadas) y SQLite en modo WAL con índices en `validations(sha)` y `results(sha)`.
11. **Estructura de tabla con modelo** (Table Transformer o similar, solo Python) evaluado contra tu alineación actual con una métrica de tabla; solo adoptarlo si gana en el conjunto de oro.
12. **Extractor con layout entrenado localmente** con tus correcciones (solo con ≥ cientos de facturas por tipo y evaluando en plantillas no vistas; ver advertencia de cola larga).
13. **CI** (GitHub Actions) con la batería de pruebas y un presupuesto de rendimiento (guardado, tabla de 1000).

## 5. Buenas prácticas de tuning (procedimiento)

1. Congelar el conjunto de oro y registrar la línea base (exactitud por campo, % sin tocar, segundos por factura).
2. Cambiar **una** perilla a la vez y re-medir en el mismo conjunto; aceptar solo si no empeora ningún campo crítico (comparar con intervalo de Wilson, no con puntos).
3. Perillas del aplicativo y qué mueve cada una:
   - **A priori y pesos de motor** (`prior` por motor): afectan la votación mientras hay pocas validaciones; con >20 facturas domina lo aprendido.
   - **Umbrales de confianza** y penalizaciones (error señalado, plantilla, emisor/dirección): definen cuánto se revisa; ajustarlos con la calibración (P1-4), no a ojo.
   - **`modo_rapido_pdf_digital`:** acelera PDFs digitales omitiendo motores de imagen; evaluar con el conjunto de oro antes de activarlo.
   - **Escala de render y motor con realce** (`ingest.py`, límite de lado máximo): más resolución ayuda en escaneos pobres y cuesta tiempo; decidir por calidad de imagen.
   - **Memoria por RUC:** apagada; activarla solo si las facturas del mismo emisor son realmente idénticas.
   - **Concurrencia:** con 2 núcleos la prueba de carga mostró que más hilos no ayudan; los motores pesados se agrupan por modelo.
4. Registrar cada cambio (fecha, perilla, antes/después) para poder revertir; el paquete de aprendizaje portable ya sirve como respaldo.
5. Revisar mensualmente la matriz de errores señalados (tipo × campo × motor): un tipo dominante indica dónde actuar (lectura → imagen/motor; campo equivocado → reglas/plantilla; formato → normalización).

## 6. Orden de ejecución sugerido

Semana 1: P0 (1–3) y corrección ya hecha de la huella de versión. Semana 2: P1-4 y P1-7. Semana 3: P1-5, P1-6, P1-8. Luego P2 según el tamaño que alcance el volumen de facturas.

## 7. Auditoría de ingeniería con la lente de Ponytail (13-dic-2026)

Ponytail es una skill que fuerza a escribir lo mínimo: ¿tiene que existir?, ¿ya está en el código?, ¿lo hace la biblioteca estándar?, ¿una función nativa?, ¿una sola línea?, y recién entonces lo mínimo que funcione más una prueba chica. Aquí se aplicó su modo *audit* (puntos de entrada → flujo de datos → carga → hallazgos ordenados).

**Puntos de entrada:** `server.py` (rutas HTTP), `Core` (cola y trabajadores), `export.py`, `app.js` (UI).
**Carga real:** el cuello es el OCR (segundos por factura); el servidor solo mueve JSON (≈1 MB a 1000 docs).

| # | Hallazgo | Estado |
|---|---|---|
| 1 | Bug: `/api/export_status` y otras rutas con `?id=` fallaban (500) porque `route_get` no recibía la consulta | Corregido (se guarda `self._url`) |
| 2 | Bug previo: `/api/export.json` pasaba un `dict` a `write_bytes` | Corregido |
| 3 | `favicon.ico` daba 404 en cada carga | Corregido (204) |
| 4 | Exportar bloqueaba la petición HTTP sin dar señales | Ahora es un trabajo en segundo plano con fases, tiempos y barra |
| 5 | Sin visibilidad de memoria | Nuevo panel «Salud» (RAM/CPU, cola, disco, consejos) y píldora RAM en cabecera |
| 6 | Dependencia nueva evitada | RAM con `ctypes`/`/proc` (stdlib); `psutil` solo si ya está instalado |
| 7 | `/api/state` envía todas las filas | Aceptable hasta ~2 000 docs; si crece, paginar (propuesta P1 ya listada) |
| 8 | Código sin uso | Búsqueda automática: ninguna función huérfana (`download_models` y `redirect_request` son usadas por instalador/stdlib) |

**Regla de mantenimiento:** antes de agregar una pieza, comprobar la escalera de Ponytail; todo lo nuevo de esta entrega usa solo biblioteca estándar y una prueba.
