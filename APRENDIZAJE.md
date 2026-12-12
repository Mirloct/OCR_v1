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
