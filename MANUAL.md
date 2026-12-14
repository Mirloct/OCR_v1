# Manual de uso: Factura OCR local

Convierte facturas electrónicas peruanas (PDF, foto, XML, Excel y más) en una tabla de Excel. Todo corre en tu computadora; las facturas no salen de ella.

## 1. Instalar (una sola vez)

Necesitas Python 3.10 a 3.13, Git, unos 3 GB libres e internet.

1. Abre una terminal (CMD, PowerShell, o Terminal en Mac/Linux).
2. Escribe:

       git clone https://github.com/Mirloct/OCR_v1.git
       cd OCR_v1
       python iniciar.py

   En Mac o Linux usa `python3 iniciar.py`.
3. La primera vez tarda varios minutos: instala las librerías y descarga los modelos. Las siguientes veces abre en segundos.

Se abre una página en tu navegador. Mientras trabajes, deja abierta la ventana de la terminal. Para cerrar la app, pulsa Ctrl+C o cierra esa ventana.

Para actualizar: `git pull` y luego `python iniciar.py`.

**Dependencias automáticas:** cada vez que arrancas, la app compara `requirements.txt` con lo instalado. Si falta una librería, o está en otra versión, la instala en ese momento y sigue abriendo, sin que tengas que salir ni hacer nada. Solo necesita internet cuando algo falta.

## 2. Usar la app en 5 pasos

**Paso 1. Cargar.** En la pestaña **1 · Cargar y procesar**, arrastra tus facturas a la caja punteada, o usa «Elegir archivos» o «Elegir carpeta». Puedes subir un archivo o cientos. Sirven PDF, PNG, JPG, XML de SUNAT, Excel, ZIP y más.

**Paso 2. Procesar.** Si dejas marcado «procesar al cargar», empieza solo. Si no, pulsa **Procesar pendientes**. Verás una barra de avance. Los archivos que ya se leyeron no se vuelven a leer.

**Paso 3. Revisar la lista.** Cada fila es una factura. Mira estas columnas:

| Columna | Qué te dice |
|---|---|
| **Revisión** | *Por revisar*: el sistema la leyó, pero nadie la confirmó. *Revisada ✓*: tú la confirmaste. *No se pudo leer*: el archivo falló. *Sin leer*: aún no se procesa. |
| **Copia de otra factura** | Si el mismo RUC y número vienen en dos archivos, la primera es *Original* y la otra *Copia de «archivo»*. Solo la original cuenta en los totales. |
| **Lectura** | *al día*: leída con la versión actual. *reintentar*: algún motor falló. *desactualizado*: cambió el programa, conviene releer. |
| **Descripción** | La glosa de la factura, tal cual. |
| **Alertas** | Conflictos entre lectores, palabras por revisar (posibles palabras cortadas) u observaciones, por ejemplo cuando subtotal + IGV no suma el total. |

**Paso 4. Validar.** Haz clic en una factura, o abre la pestaña **2 · Validar**.
- A la izquierda ves la imagen. A la derecha, cada campo con su valor final y las propuestas de cada motor.
- Si el valor es correcto, no hagas nada. Si no, haz clic en la propuesta correcta o escribe el valor.
- Los campos con asterisco (*) son críticos: número, RUC, fecha, moneda y total.
- Abre **Descripción y cuotas** para corregir la descripción. Lo que escribas se guarda y se exporta tal cual.
- Si la app ve una palabra cortada, por ejemplo «SERV CIO», aparece arriba una **sugerencia** («SERVICIO») con un botón **Aplicar**. Solo se cambia si tú lo aceptas.
- Escribe tu nombre en «Revisor» y pulsa **Guardar validación y seguir**.

**Paso 5. Exportar.** En la pestaña 1, pulsa **Excel consolidado** (o **CSV**).

## 3. Qué trae el Excel

| Hoja | Contenido |
|---|---|
| **Resumen** | Totales por moneda, monto por mes, principales emisores, estado de revisión y calidad de lectura, con gráficos. |
| **Facturas** | Una fila por factura: estado, datos, descripción y observaciones. |
| **Detalle** | Una fila por línea de la factura (cantidad, unidad, descripción, valor unitario e importe). |
| **Cuotas** | Cuotas de pago, si las hay. |
| **Comparacion_modelos** | Qué leyó cada motor en cada campo. |
| **Ranking_modelos** | Qué motor acierta más, según tus validaciones. |
| **Transcripcion** | Texto completo leído por cada motor. |
| **Errores** | Archivos o motores que fallaron. |

En el Resumen, cada factura cuenta una sola vez y los soles no se suman con los dólares.

## 4. Las otras pestañas

- **3 · Modelos:** muestra qué lector acierta más con tus validaciones. Mientras más facturas valides, mejor elige. Con menos de 20 validadas, el resultado es provisional.
- **4 · Resumen:** los mismos gráficos del Excel, dentro de la app.
- **5 · Diagnóstico:** guarda registros y copias para investigar errores. Ahí puedes descargar un paquete anónimo para pedir ayuda.

## 5. Problemas frecuentes

| Qué pasa | Qué hacer |
|---|---|
| Sale «N lecturas fallaron en algún motor» | Un lector falló, pero los demás sí leyeron. Abre la factura en **Validar**: arriba dice «Falló <motor>: <mensaje>». Copia ese texto y envíalo para revisarlo. |
| Un motor aparece apagado | No se instaló bien. Ejecuta `python instalar.py` y revisa que haya internet. |
| Un valor salió mal | Corrígelo en **Validar**. Tu corrección queda guardada y ayuda a elegir al mejor motor. |
| Una factura figura como «Copia» | Es la misma factura en otro archivo. No hace falta validarla dos veces. |
| La app no abre en el navegador | Mira en la terminal la dirección `http://127.0.0.1:…` y pégala en tu navegador. |

## 6. Cuidados importantes

- **Exportaciones:** cada vez que descargas el Excel, el CSV o un zip, se guarda también en la carpeta `outputs/` del proyecto con nombre `procesamiento_AAAA-MM-DD_HH-MM-SS.xlsx` (fecha y hora de la exportación).
- **«Limpiar facturas»** vacía la lista para cargar otras y **conserva lo aprendido** (tus validaciones, los aciertos de cada motor y las reglas). Puedes revisar por bloques sin perder avance. **«Reiniciar aprendizaje»** sí lo borra todo y no se puede deshacer (pide escribir REINICIAR). Si ves un error, primero copia el mensaje.
- La carpeta `data/` guarda tus facturas **sin cifrar**. No la pongas en una carpeta sincronizada con la nube.
- Nada se aprueba solo: los valores son propuestas hasta que tú los validas.
- No subas facturas reales a GitHub. Las carpetas `data/` y `facturas/` están excluidas a propósito.
- La app no consulta SUNAT ni verifica firmas digitales.
- Antes de usar facturas reales de tu organización, confirma con Seguridad de la Información que puedes instalar las librerías y los modelos.

## 7. Uso por lote, sin la web

    python iniciar.py --carpeta C:\ruta\facturas --salida consolidado.xlsx

Lee todos los archivos de la carpeta y genera el Excel directamente.

## Confianza de lectura

Cada campo y cada factura muestran un nivel de confianza (**Alta ≥ 85 %**, **Media 60–85 %**, **Baja < 60 %**) con una barra de color; pasa el mouse para ver por qué.

- Combina el acuerdo entre motores independientes, el historial de aciertos de cada motor (lo que aprendes al validar) y validaciones como el dígito verificador del RUC, el cuadre subtotal + IGV = total y el formato de la serie-número.
- **Un campo clave débil limita a toda la factura:** si el total, el número, el RUC, el emisor, la dirección o la descripción están dudosos, la factura no puede salir con confianza alta.
- En «1 · Cargar» puedes filtrar por nivel; en «4 · Resumen» ves cuántas facturas tienen confianza alta y, cuando ya revisaste facturas, si los niveles se cumplen.
- Mientras no haya facturas revisadas, los porcentajes son una estimación.
- Las facturas que revisaste aparecen como **Verificada**.

## Descripciones y reglas

- En «2 · Validar», cada línea de detalle tiene **Quitar línea** (si el OCR inventó una descripción que no existe) y **＋ Agregar línea**. Las líneas vacías no se guardan.
- En «5 · Diagnóstico», cada regla aprendida se puede **Desactivar** (se conserva y se puede reactivar) o **Eliminar** (no se vuelve a aprender sola). Después reprocesa para que surta efecto.
- El **historial de reglas** (aprendidas, desactivadas, activadas, eliminadas) queda en `data/reglas_historial.jsonl` y no se borra nunca, ni con «Limpiar facturas» ni con «Reiniciar aprendizaje».

## Actividad (menú izquierdo)
Un panel a la izquierda registra lo que haces: «Carpeta X cargada», «Archivo X cargado», «N archivos cargados», procesos, revisiones, reglas, exportaciones y limpiezas. Se guarda en `data/actividad.jsonl` (solo se agrega; no se borra con *Limpiar facturas* ni *Reiniciar aprendizaje*). Arrastrar una carpeta ahora recorre sus subcarpetas y el nombre muestra la subcarpeta (`enero/factura.pdf`).

## Revisión: prioridad, zonas y código de producto
- **Cola por desconfianza:** en *Validar*, «‹ ›» y el paso automático tras guardar llevan siempre a la factura pendiente con menor confianza (la lista muestra el %). Las revisadas quedan al final.
- **Marcar zona:** el botón «▭ Marcar zona» de cada campo permite dibujar un rectángulo sobre la imagen donde está la respuesta. Se lee el texto de esa zona con los motores y se rellena el campo. Al guardar, la zona se registra: (1) enseña la etiqueta que acompaña al valor (reglas aprendidas) y (2) crea una *plantilla del emisor*: en facturas nuevas del mismo RUC aparece la propuesta «📍 zona aprendida». *Reiniciar aprendizaje* borra las plantillas; *Limpiar facturas* no.
- **Código:** las líneas de detalle tienen su columna *Código* (entre Unidad y Descripción). Solo lo que dice la columna Descripción llega a la descripción. Los códigos que ya confirmaste se reconocen aunque el OCR dañe un carácter (p. ej. `5ERV001` → `SERV001`).

## Aprendizaje portátil
En *Ingesta → Aprendizaje portátil*: exporta/importa el aprendizaje en un .zip. Se respalda solo en `~/ocr_facturas_conocimiento/`; si borras o actualizas el proyecto, usa «Reincorporar respaldo guardado». Detalle en `APRENDIZAJE.md`.


## Elegir el valor de cada celda de las líneas de detalle

En «Validar», cada celda de la tabla de líneas (cantidad, unidad, código, descripción, V. unitario, importe) tiene un botón **▾**. Al pulsarlo se ve lo que leyó cada modelo en esa línea (sin repetir valores iguales, con el nombre de los modelos que coinciden): elige el que dice la factura y se pone en la celda. Si los modelos no coinciden, el botón se pinta de naranja y muestra cuántas lecturas distintas hay (▾ 3). Si ninguno acierta, **«▭ Marcarlo en la imagen»** te deja dibujar un rectángulo sobre la factura y se toma el texto de esa zona.

## Tiempos de las últimas ejecuciones

Cada vez que termina un procesamiento se guarda una línea en `data/ejecuciones.jsonl` (no se borra con «Limpiar facturas»). El Excel trae dos hojas nuevas: **Ejecuciones** (inicio, fin, duración, documentos, tareas, segundos por documento y cuánto se había estimado al arrancar, con su error en %) y **Ejecuciones_motores** (tareas, segundos y % del tiempo de cada motor en cada ejecución; el de mayor % es el que hay que atacar para ganar velocidad).


## Zona de Descripción y cuotas
Sobre la tabla de detalle, pulsa «▭ Marcar zona de Descripción y cuotas» y arrastra un rectángulo sobre toda la tabla en la imagen. Las líneas y cuotas se vuelven a leer solo desde esa zona; corrige lo que haga falta y guarda. En las facturas siguientes del mismo emisor la tabla se lee sola desde esa zona. En Diagnóstico ves si el error de descripción va bajando.


## Salud, progreso de guardado y exportación
- Pestaña **6 · Salud**: RAM del aplicativo y de la PC, CPU, cola de lectura, disco y consejos; se actualiza cada 2 s. La píldora «RAM» de la cabecera muestra el consumo en todo momento.
- La lista de actividad de la izquierda muestra una tarjeta con barra de **carga de archivos** (archivos/s y tiempo restante) y de **procesamiento**.
- Al **guardar una validación** y al **exportar** (Excel, CSV, JSON) aparece una barra con las fases, los segundos de cada una, el tamaño del archivo y el tiempo total.
