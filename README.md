# Factura OCR local

📘 **¿Primera vez? Lee el [MANUAL.md](MANUAL.md)** (instalación y uso paso a paso).

Ingesta, OCR multi-motor, votación, validación humana y consolidado Excel de comprobantes electrónicos peruanos. Todo corre en tu PC; la web solo escucha en `127.0.0.1`.

## Instalar en cualquier máquina (Windows, macOS o Linux)
Requisitos: **Python 3.10 a 3.13** (python.org; en Linux además `python3-venv`), **Git**, unos 3 GB libres y conexión a internet la primera vez. No se necesita GPU ni programas aparte.

    git clone https://github.com/Mirloct/OCR_v1.git
    cd OCR_v1
    python iniciar.py          (en macOS/Linux: python3 iniciar.py)

La primera vez crea `.venv`, instala las librerías y descarga los modelos (varios cientos de MB). Después abre la web en tu navegador (`http://127.0.0.1:<puerto>`). Pon tus facturas en cualquier carpeta y arrástralas a la página; `facturas/` y `data/` están excluidas de Git a propósito, para que **ninguna factura real se suba al repositorio por accidente**. Para actualizar: `git pull` y `python iniciar.py`. Al arrancar, la app compara `requirements.txt` con lo instalado (librería por librería y por versión) y, si falta o cambió algo, lo instala en el momento y sigue abriendo; no hace falta salir. Si no falta nada, abre directo.

## Arranque
Desde esta carpeta, en una terminal (CMD, PowerShell o Anaconda Prompt):

    python iniciar.py

La primera vez instala las librerías en `.venv` (necesita internet y Python 3.10–3.13); después solo abre la web. También funciona con doble clic si Windows tiene asociados los archivos `.py` a Python. Para reinstalar: `python instalar.py`. Para detener: Ctrl+C o cierra la ventana.

Pestaña 1: arrastra archivos o una carpeta. Pestaña 2: valida. Pestaña 3: ranking de modelos. Pestaña 4: resumen con gráficos. Pestaña 5: diagnóstico.

Lote sin web: `python iniciar.py --carpeta C:\ruta\facturas --salida consolidado.xlsx`

## Formatos
PDF (digital o escaneado), PNG, JPG, TIFF, WEBP, BMP, GIF, XML UBL de SUNAT, ZIP (ignora el CDR `R-*.xml`), correo .eml, Excel .xlsx, CSV, Word .docx, HTML y TXT. El tipo se decide por el contenido, no por la extensión.
Un Excel/CSV con columnas como *Numero*, *RUC Proveedor*, *Total* se trata como listado: una factura por fila.
Opcionales: `.xls` antiguo (`pip install xlrd`), HEIC de iPhone (`pip install pillow-heif`).
Límites: 60 MB por archivo, 30 páginas, 500 entradas por ZIP o listado.

## Motores (champion y challengers)
La app usa **siempre todos los motores disponibles**; no se pueden desmarcar. Todo se instala con `pip`; no requiere programas aparte.

| Motor | Cuándo corre | Observación |
|---|---|---|
| XML UBL | XML y ZIP | |
| Columnas del listado | Excel/CSV por filas | |
| Texto nativo + reglas | PDF digital, Excel, Word | |
| PP-OCRv6 small (ONNX) | PDF e imágenes | multilingüe, incluye español |
| PP-OCRv6 + corrección de iluminación | PDF e imágenes | misma familia: cuentan como un voto |
| EasyOCR español (torch) | PDF e imágenes | el más lento en CPU |
| docTR (con OnnxTR) | PDF e imágenes | no lee ñ ni á í ó ú |

`python instalar.py` descarga las librerías y los pesos de EasyOCR y docTR (varios cientos de MB, solo la primera vez).
Tesseract y Ollama son programas aparte y están desactivados; `"motores_externos": true` en `config.json` los reactiva.

## Qué significan «Revisión» y «Copia de otra factura»
**Revisión** dice si una persona ya confirmó la factura:

| Etiqueta | Significa |
|---|---|
| Sin leer | Cargada, aún sin procesar. |
| **Por revisar** | El OCR ya la leyó, pero nadie la ha confirmado. Los valores son propuestas. |
| **Revisada ✓** | Tú la confirmaste en «2 · Validar»: es la versión final. |
| No se pudo leer | El archivo está dañado o ningún motor pudo leerlo. |

**Copia de otra factura**: si el mismo RUC emisor y el mismo serie-número aparecen en dos archivos (por ejemplo la foto y el PDF de la misma factura), la primera que cargaste figura como *Original* y las demás como *Copia de «archivo»*. En el Resumen y en los totales solo cuenta la original. El Excel trae la columna `repetida_con`.

## Descripción tal cual
La glosa de **Descripción** se conserva como viene en la factura (mayúsculas, tildes, números, renglones). Aparece en la lista de documentos, en la hoja `Facturas` (columna `descripcion`: un renglón por línea de detalle), en la hoja `Detalle` (una fila por línea) y en el CSV. En «2 · Validar» puedes corregirla si el OCR se equivocó: lo que escribas se guarda y se exporta exactamente así. Un XML UBL trae la descripción exacta. Los motores OCR pueden confundir caracteres: revisa las descripciones importantes.

## Palabras cortadas o dañadas
Si el OCR parte una palabra («SERV CIO», le faltó una I) o daña un carácter («FACTURACIÃN»), la app **lo anota y sugiere la corrección** («SERVICIO», «FACTURACIÓN»); no cambia el texto por su cuenta. Aparece:
- en «2 · Validar», con el botón **Aplicar** junto a cada sugerencia;
- en la lista de documentos (Alertas: «palabras por revisar»);
- en el Excel: hoja `Facturas`, columna `observaciones` («Revisar descripción línea 1: «SERV CIO» ¿SERVICIO?»), y hoja `Detalle`, columna `sugerencia` con la descripción ya corregida.

Revisa descripción, emisor, receptor y dirección. Usa el diccionario español de la librería `pyspellchecker` (solo Python). Solo detecta palabras partidas y caracteres dañados, no errores en palabras completas ni nombres propios. Lo que ya validaste no se vuelve a sugerir, y las palabras que confirmas se recuerdan.

## Resumen y gráficos
Pestaña **4 · Resumen** y hoja **Resumen** del Excel (primera hoja, con gráficos nativos de Excel): facturas distintas y copias excluidas, totales por moneda (soles y dólares nunca se suman entre sí), monto por mes de emisión, principales emisores, estado de revisión y calidad de lectura de los campos críticos. Está en una hoja propia porque `Facturas` y `Detalle` son tablas para filtrar y los gráficos taparían las filas. Solo suma lo que se pudo leer; lo que falta se informa aparte.

## Qué ya está mapeado (no se reprocesa de más)
Cada archivo se reconoce por su contenido (huella SHA-256), aunque cambie de nombre. La columna **Mapeo** indica:

| Mapeo | Significado | «Procesar pendientes» |
|---|---|---|
| al día | leído por todos los motores con la versión actual | no lo toca |
| sin procesar / faltan motores | nunca leído, o instalaste un motor nuevo | lee solo lo que falta |
| reintentar | un motor falló | repite ese motor |
| desactualizado | cambiaron las reglas o el código de lectura | lo vuelve a leer |

Lo que ya **validaste** no se relee solo al cambiar las reglas. Para forzar: «reprocesar todo» o «Reprocesar este». La misma factura en dos archivos distintos (foto y PDF) sí se lee dos veces y queda marcada como *duplicado*.

## Cómo vota y cómo elige el mejor modelo
- **Comité ("MoE")**: no es una red Mixture-of-Experts; es un conjunto de expertos con enrutamiento por tipo de archivo y voto ponderado por campo. Motores de la misma familia cuentan como un voto. Un RUC con dígito verificador inválido pesa menos. Si subtotal + IGV no cuadra, se busca la combinación de candidatos que sí cuadra. Si hay XML, el XML manda.
- **Aprendizaje**: cada validación actualiza el peso de cada motor en cada campo. No reentrena los modelos.
- **Champion**: mayor límite inferior de Wilson (95 %) en campos críticos. Es *provisional* hasta 20 documentos validados. El límite es orientativo: los campos de una misma factura no son independientes.
- **Revisión ciega**: oculta el motor y no prellena, para no sesgar la evaluación. Úsala en una muestra.

## Diagnóstico y mejora automática
| Qué | Dónde (dentro de `data/`) |
|---|---|
| Log de eventos, sin nombres ni valores | `logs/app.log` (rota a 5 MB, 5 respaldos) |
| Copia del archivo subido, páginas como imagen, métricas de calidad, última lectura de cada motor | `copias/<sha>/` |
| Entorno, versiones, configuración, eventos y resultado completo de cada corrida | `runs/<fecha-hora>/` |
| Causa raíz de cada error contra tus validaciones | `reporte_rca.md` y pestaña 5 |
| Etiquetas aprendidas | `reglas_aprendidas.json` |
| Historial de reglas (no se borra) | `reglas_historial.jsonl` |
| Exportaciones (Excel, CSV, zips) | carpeta `outputs/`, con nombre `procesamiento_AAAA-MM-DD_HH-MM-SS.xlsx` |

Mejora automática, en segundo plano tras cada validación:
- **Etiquetas**: si el valor correcto estaba en el texto con una etiqueta desconocida, se prueba como regla nueva sobre todo lo validado. Se adopta solo si corrige 2 documentos o más y no empeora ningún campo. Se puede quitar en la pestaña 5. Vale para total, subtotal, IGV, fechas, moneda, forma de pago, pendiente y detracción.
- **Memoria por emisor**: con un RUC ya validado, se propone su nombre y dirección confirmados.
- **Pesos del comité**: como se describe arriba.

La app **no** modifica su propio código ni reentrena modelos. Los errores de otra clase (imagen ilegible, ítems, diseños nuevos) requieren cambiar el programa con el reporte en la mano.
Para una revisión externa usa el **paquete anónimo** (estructura enmascarada, errores, tiempos y métricas). El **paquete completo** lleva las facturas. Las copias crecen con el uso: «Limpiar facturas» vacía la lista y **conserva lo aprendido** (validaciones, aciertos por motor, reglas y las lecturas de las facturas validadas); solo «Reiniciar aprendizaje» lo borra.

## Datos y seguridad
- `data/` guarda copias de los archivos, logs, resultados y validaciones **sin cifrar**. «Limpiar facturas» borra los archivos originales, pero las lecturas (texto OCR) y validaciones de las facturas ya revisadas se quedan en `data/` para el aprendizaje; «Reiniciar aprendizaje» elimina todo. No pongas la carpeta en una ubicación sincronizada a la nube.
- Cualquier proceso o usuario de la misma PC que acceda a `127.0.0.1` puede abrir la app mientras está encendida.
- No consulta SUNAT, no verifica firma digital, XSD ni CDR. Ningún resultado se aprueba solo.
- Antes de usar facturas reales de tu organización, confirma con Seguridad de la Información que puedes instalar estas librerías y modelos.

## Pruebas
    .venv\Scripts\python.exe -m unittest discover -s tests -v
    .venv\Scripts\python.exe tests\make_samples.py samples     (facturas sintéticas para practicar)
(`reportlab` es opcional y agrega una muestra de PDF digital.)

## Actividad (menú izquierdo)
Un panel a la izquierda registra lo que haces: «Carpeta X cargada», «Archivo X cargado», «N archivos cargados», procesos, revisiones, reglas, exportaciones y limpiezas. Se guarda en `data/actividad.jsonl` (solo se agrega; no se borra con *Limpiar facturas* ni *Reiniciar aprendizaje*). Arrastrar una carpeta ahora recorre sus subcarpetas y el nombre muestra la subcarpeta (`enero/factura.pdf`).

## Revisión: prioridad, zonas y código de producto
- **Cola por desconfianza:** en *Validar*, «‹ ›» y el paso automático tras guardar llevan siempre a la factura pendiente con menor confianza (la lista muestra el %). Las revisadas quedan al final.
- **Marcar zona:** el botón «▭ Marcar zona» de cada campo permite dibujar un rectángulo sobre la imagen donde está la respuesta. Se lee el texto de esa zona con los motores y se rellena el campo. Al guardar, la zona se registra: (1) enseña la etiqueta que acompaña al valor (reglas aprendidas) y (2) crea una *plantilla del emisor*: en facturas nuevas del mismo RUC aparece la propuesta «📍 zona aprendida». *Reiniciar aprendizaje* borra las plantillas; *Limpiar facturas* no.
- **Código:** las líneas de detalle tienen su columna *Código* (entre Unidad y Descripción). Solo lo que dice la columna Descripción llega a la descripción. Los códigos que ya confirmaste se reconocen aunque el OCR dañe un carácter (p. ej. `5ERV001` → `SERV001`).

## Reentrenamiento y aprendizaje portátil
Ver `APRENDIZAJE.md`: qué se registra de cada corrección, qué aprende la app y cómo exportar/importar el aprendizaje (y el respaldo automático fuera del proyecto).
