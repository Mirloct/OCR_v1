# Reentrenamiento: cómo aprende la app y cómo no perder lo aprendido

## Principios (de la práctica en Document AI / IDP / MLOps)
1. **Cada corrección es dato de entrenamiento.** Se guarda lo que propuso el sistema *junto* con lo que corrigió la persona, no solo el resultado final (almacén de «verdad de campo» separado de la extracción).
2. **Revisar primero lo más incierto** (aprendizaje activo por incertidumbre): la cola de *Validar* va de menor a mayor confianza.
3. **Nada entra sin compuerta.** Una regla nueva solo se acepta si ninguna factura ya validada empeora (conjunto de validación propio). Pasa igual con las reglas importadas.
4. **Todo es reversible y auditable:** reglas con desactivar/eliminar, historial permanente de reglas, bitácora permanente de correcciones, copias de seguridad automáticas.
5. **Versionar y portar el conocimiento**, separado del código y de los archivos del proyecto.

## Qué se registra en cada revisión (`correcciones` en la validación y `data/correcciones.jsonl`)
- **Campos:** propuesta del comité y nivel de acuerdo, lo que dijo cada motor, valor final y *cómo* se decidió: confirmado · corregido · completado · vaciado · elegido de un motor · leído de una zona marcada · escrito a mano.
- **Líneas de detalle:** líneas quitadas, agregadas y celdas editadas (cantidad, unidad, código, descripción, V. unitario, importe) con antes/después.
- **Texto:** palabras que cambiaste (mal leída → correcta) y sugerencias que aplicaste o ignoraste.
- **Zonas** marcadas sobre la imagen, y el **tiempo** que tomó la revisión.

## Qué aprende de eso
| Señal | Efecto |
|---|---|
| Valor final vs. lectura de cada motor | Pesos por motor y por campo (media Beta) y campeón por intervalo de Wilson |
| Zona marcada | Reglas de etiqueta (con prueba de no regresión) y **plantilla por RUC emisor** (propuesta «📍 zona aprendida») |
| Palabras corregidas | Sugerencia «ya la corregiste antes» y confusiones de un carácter (≥ 2 veces) que dan una palabra conocida |
| Textos validados | Vocabulario: no se vuelve a sugerir lo ya confirmado |
| Códigos validados | Se separan de la descripción y se corrigen lecturas con 1 carácter dañado |
| Emisor ya validado (mismo RUC) | **No se aplica** (apagado por defecto): cada factura muestra lo que se lee de ella. Se puede encender con `"memoria_por_ruc": true` en `config.json` |

## Aprendizaje portátil
- **Exportar aprendizaje** (pestaña *Ingesta*): `.zip` con revisiones + correcciones, reglas, plantillas, vocabulario e historial. Versión **solo reglas** (sin valores de facturas) para compartir. Nunca incluye imágenes ni archivos originales.
- **Importar aprendizaje:** suma a lo que ya hay. No borra nada, no pisa facturas que ya revisaste aquí, verifica la huella SHA-256 de cada archivo y rechaza paquetes con archivos ajenos. Las reglas importadas se prueban contra tus facturas validadas y se rechazan si empeoran alguna.
- **Respaldo automático** en `~/ocr_facturas_conocimiento/conocimiento_actual.zip` (fuera del proyecto; configurable con `carpeta_conocimiento` en `config.json`) después de cada revisión. Antes de *Reiniciar aprendizaje* se guarda además una copia con fecha (y otra en `outputs/`).
- Al abrir un proyecto nuevo/limpio, si hay un respaldo con más aprendizaje, aparece **«Reincorporar respaldo guardado»**.

## Pendiente a futuro (no implementado)
Decaimiento por antigüedad de las validaciones (deriva), reentrenar modelos de reconocimiento (hoy se aprende alrededor de ellos, sin tocar sus pesos), y segundo revisor en facturas dudosas para medir acuerdo entre personas.

Fuentes: LlamaIndex (feedback loops en extracción), AWS Builder Center (HITL y almacén de verdad de campo), ABBYY (IDP feedback loop), MLflow / LaunchDarkly / se-ml (versionado, compuertas y bucles de retroalimentación), DFKI (aprendizaje por retroalimentación para corrección post-extracción), Docsumo (corrección de caracteres con matrices de confusión).


## Zona de «Descripción y cuotas» (la tabla)

La descripción es donde los motores más se confunden: el encabezado, el pie de página, sellos o textos vecinos se pegan a la glosa.
En la revisión, el botón **▭ Marcar zona de Descripción y cuotas** (sobre la tabla) te deja dibujar un rectángulo sobre toda la tabla de detalle.
- Cada motor vuelve a armar las líneas y cuotas usando **solo** lo que leyó dentro de esa zona; se propone el motor que mejor arma las líneas y tú corriges.
- Al guardar, la zona se aprende **por emisor** (RUC) en `plantillas.json`. En las siguientes facturas de ese emisor (y en los reprocesos) las líneas se arman automáticamente desde esa zona, sin ruido de fuera de la tabla; si la zona no rinde líneas (otro diseño), se deja la lectura original.
- Las correcciones de texto que haces (palabras mal leídas, confusiones de letras) siguen alimentando las sugerencias.
- La pestaña Diagnóstico muestra «¿Mejora la lectura de la descripción?»: porcentaje de líneas que tuviste que corregir en las primeras vs. las últimas facturas revisadas, y con zona vs. sin zona. Esa cifra debe bajar con el tiempo.
- El botón ⚑ «Se equivocó» se eliminó: no cambiaba la lectura (solo un ajuste menor de confianza con muchas marcas).

Fundamento (prácticas actuales): registrar toda corrección como verdad de campo y medir tasas de error por campo/motor
([AWS: HITL para extracción de documentos](https://builder.aws.com/content/3HR4WZAl4gsTJ02TR1ACFzwJ2Gb/building-a-human-in-the-loop-review-system-for-ai-document-extraction),
[Docsumo](https://docsumo.com/blog/human-in-the-loop-systems)); feedback estructurado que nombra el patrón de error y distingue semántico vs. de diseño
([MADP, arXiv 2605.17159](https://arxiv.org/pdf/2605.17159)); tipos «faltante» / «mal clasificado» en extracción clave-valor
([US 12602947](https://image-ppubs.uspto.gov/dirsearch-public/print/downloadPdf/12602947)); errores de OCR por sustitución, omisión, inserción y confusión de caracteres parecidos
([arXiv 2604.08115](https://arxiv.org/pdf/2604.08115), [arXiv 2610.22726](https://arxiv.org/pdf/2610.22726));
desalineación clave-valor y corrupción numérica ([arXiv 2609.17538](https://arxiv.org/pdf/2609.17538));
revisar primero lo incierto o en conflicto ([arXiv 2312.09880](https://arxiv.org/pdf/2312.09880)); taxonomía corta y excluyente con «otro» ([arXiv 2306.15777](https://arxiv.org/pdf/2306.15777)).

## Plantillas (diseño de factura por emisor)

Al marcar zonas, se guarda la plantilla del emisor (RUC). En una factura nueva del mismo emisor:
1. Se lee cada zona aprendida y se compara con lo que leyó el comité en toda la página.
2. Si coinciden la mayoría de los campos comparables, se **reconoce la plantilla** («📍 Plantilla reconocida»); si no, es **otro diseño del mismo emisor** y su plantilla no se usa («⚠ otro diseño»), para que un diseño viejo no contamine uno nuevo.
3. Con plantilla reconocida: la zona que coincide con el comité sube un poco la confianza del campo; la que discrepa la baja y lo explica, así la factura sube en la cola de revisión.
4. Al guardar una factura con zonas, las pendientes del mismo emisor se recalculan de inmediato.
Nunca se sobrescribe un valor: la zona es evidencia y candidato, el valor final lo decide la factura y tú.
Pendiente (no hecho): aprender columnas de la tabla por plantilla (la zona de celda aún no se guarda como plantilla).

## Sentido de Emisor y Dirección del emisor
- Un nombre de emisor con estructura de dirección (empieza con AV./JR./CALLE…, o junta número, lote/manzana, urbanización, km, distrito-provincia-departamento) pierde peso en la votación: gana la lectura de otro motor que sí parezca nombre, aunque el motor «mejor» diga otra cosa.
- Si el emisor es igual a la dirección del emisor, se busca entre las lecturas de los motores una que no se repita; si no hay, queda en «conflicto», con la confianza muy baja y un aviso en la factura.
- Al guardar, si el emisor parece dirección o repite la dirección, el botón pide confirmar (segundo clic), igual que con campos críticos vacíos.


## Nombres y direcciones: cada factura se lee sola
Emisor, receptor y dirección del emisor salen **solo y exclusivamente de la factura que se está leyendo**. Se eliminó la memoria por RUC (ya no existe, ni siquiera opcional); las sugerencias para esos campos no usan el vocabulario ni las correcciones de otras facturas; y la zona aprendida de un emisor no sube la confianza de un nombre o dirección (solo puede bajarla si dice algo distinto). Lo que sí se comparte entre facturas: pesos por motor y campo, reglas de etiquetas, códigos de producto confirmados y la zona de la tabla de detalle.
