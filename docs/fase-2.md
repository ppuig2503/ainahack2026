# Descriu: Fase 2 (horas 8 a 24)

## Alcance actualizado

El proyecto final procesa vídeos con voz original en catalán. Conserva el audio original y añade audiodescripción en catalán, subtítulos del diálogo y una pista textual de descripciones. El doblaje, la traducción, la diarización y el soporte de idiomas distintos del catalán quedan fuera del alcance actual. Esta descripción sustituye el alcance de Fase 2 de la propuesta histórica en PDF; la Fase 1 y sus tareas permanecen sin cambios.

La Fase 2 parte del MVP terminado (T1–T18) y de su contrato de segmento. La transcripción de Whisper se obtiene de tramos de voz en catalán; si el servicio no devuelve marcas de tiempo, los tiempos proceden del VAD y tienen granularidad de tramo, no de palabra. Los fragmentos son de unos 30 s y el objetivo inicial de anticipación es 60 s; ambos son configurables y se ajustan a las latencias medidas. El cliente recibe segmentos por WebSocket, sincroniza audio y subtítulos, y gestiona pausas, saltos y desconexiones. Los vídeos de demo son propios o tienen licencia abierta.

**Carriles:** A, backend y transporte; B, modelos, subtítulos y calidad; C, reproductor y demo. Las horas son orientativas desde el inicio del hackathon. Las tareas se toman sin asignar moviéndolas a *En curso*. Cada cambio respeta el contrato existente y comunica al equipo cualquier ampliación antes de integrarla. Las claves permanecen en el servidor.

**Hitos:** 8–11 transcripción y subtítulos de un vídeo corto; 11–14 integración con audiodescripción en un vídeo de 2–3 minutos; 14–17 streaming y saltos; 17–19 revisión y accesibilidad; 19–21 plugin opcional solo si el streaming está estable; 21–24 congelación, ensayo y entrega.

## T19. Transcripción de voz en catalán

**Carril:** B. Horario: 8:00 a 10:30. Depende de: T6, T8, T9 y T18. Desbloquea: T20, T21, T23.

**Objetivo:** obtener el diálogo original en catalán con tiempos utilizables para contexto y subtítulos.

**Entradas:** audio normalizado del MVP, tramos de voz del VAD y cliente AINA existente.

**Entregable:** módulo de transcripción y adaptador que recorta tramos, llama a `whisper-large-v3-ca` y devuelve texto y tiempos absolutos por tramo, con errores y texto vacío explícitos.

**Criterios de aceptación:** un vídeo catalán de demo produce tramos ordenados dentro de su duración; los tiempos coinciden con el VAD y no se inventan marcas por palabra. Se prueban audio sin voz, tramos contiguos y fallos del servicio; los límites de tamaño y duración se respetan.

**Indicaciones para el asistente:** reutilizar el cliente existente y no traducir. Documentar la precisión temporal y tratar el idioma de entrada como una condición del alcance, sin afirmar detección automática si no existe.

## T20. Subtítulos y WebVTT

**Carril:** B. Horario: 10:00 a 12:00. Depende de: T19 y T15. Desbloquea: T23, T26.

**Objetivo:** ofrecer subtítulos del diálogo catalán y una pista textual de audiodescripciones.

**Entradas:** tramos transcritos de T19 y segmentos `ad` del manifiesto del MVP.

**Entregable:** generador WebVTT para diálogo y descripciones, con pistas separadas y documentación de su entrega al cliente.

**Criterios de aceptación:** los archivos incluyen cabecera `WEBVTT`, tiempos válidos, ordenados y dentro del vídeo; los cues se muestran sincronizados en el reproductor. El texto se divide de forma legible, preferentemente en dos líneas de aproximadamente 42 caracteres, sin inventar tiempos internos. Se comprueban caracteres especiales, ausencia de diálogo y tramos largos.

**Indicaciones para el asistente:** no llamar a un traductor; si no hay alineación más fina, conservar el intervalo de voz completo e indicar la limitación.

## T21. Procesado por fragmentos y caché

**Carril:** A. Horario: 8:00 a 11:30. Depende de: T8, T9, T14 y T18. Desbloquea: T22, T23.

**Objetivo:** reutilizar el pipeline del MVP en fragmentos con resultados estables y reutilizables.

**Entradas:** vídeo catalán, duración, detección de voz y planos, caché y manifiesto del MVP.

**Entregable:** partición configurable de unos 30 s, procesamiento con contexto en bordes y caché por vídeo, fragmento y configuración; conversión a tiempos absolutos.

**Criterios de aceptación:** en un vídeo de 2–3 minutos no se duplican ni pierden segmentos en fronteras; los tiempos están dentro del vídeo; una repetición reutiliza la caché y cambiar parámetros relevantes la invalida. Errores de un fragmento quedan identificados y permiten reintento.

**Indicaciones para el asistente:** no modificar silenciosamente el contrato compartido; coordinar cualquier ampliación. Limitar concurrencia y registrar tiempos por etapa.

## T22. Planificador y transporte WebSocket

**Carril:** A. Horario: 11:00 a 15:00. Depende de: T21. Desbloquea: T23, T24.

**Objetivo:** enviar al cliente resultados disponibles por delante de la reproducción y responder a saltos.

**Entradas:** fragmentos y caché de T21, posición y estado del reproductor.

**Entregable:** planificador con objetivo configurable de 60 s de buffer y protocolo WebSocket documentado para progreso, segmentos, posición, errores y finalización.

**Criterios de aceptación:** los segmentos se entregan con tiempos absolutos y sin duplicados al cliente; tras un salto se prioriza el nuevo entorno; una desconexión y reconexión recupera el estado sin perder resultados ya guardados. Las claves nunca se envían al navegador.

**Indicaciones para el asistente:** definir identidad de vídeo y segmento, mensajes y política de reintentos; el objetivo de buffer no garantiza tiempo real si los modelos son más lentos. Medir y comunicar el estado de espera.

## T23. Integración de audiodescripción y subtítulos

**Carril:** A y B. Horario: 11:30 a 14:30. Depende de: T19, T20, T21 y T14. Desbloquea: T24, T26.

**Objetivo:** combinar audio original catalán, audiodescripción y subtítulos en un resultado coherente.

**Entradas:** transcripción, huecos, segmentos `ad`, pistas VTT y manifiesto del MVP.

**Entregable:** integración de extremo a extremo sobre un vídeo catalán de 2–3 minutos, con tiempos absolutos coherentes y metadatos de revisión preservados.

**Criterios de aceptación:** la audiodescripción en modo normal no pisa tramos de voz detectados; el audio original se conserva y se atenúa según el reproductor; subtítulos y descripciones pueden activarse independientemente. Se verifican fronteras, huecos vacíos y fallos parciales.

**Indicaciones para el asistente:** no generar doblaje ni mezclar una segunda voz de diálogo; mantener `confidence`, `review` y `mode` del contrato existente.

## T24. Reproductor para streaming y saltos

**Carril:** C. Horario: 12:00 a 17:00. Depende de: T15, T22 y T23. Desbloquea: T26, T27.

**Objetivo:** reproducir las salidas incrementales de forma accesible y sincronizada.

**Entradas:** reproductor del MVP, protocolo de T22 y pistas de T20.

**Entregable:** cliente que comunica posición, incorpora segmentos, muestra buffer y errores, y permite activar audiodescripción y subtítulos por separado.

**Criterios de aceptación:** reproducción, pausa, salto hacia delante y atrás y reconexión no repiten ni solapan audios; el volumen se restaura al terminar o interrumpir una descripción. Se muestran estados de carga y espera, los controles tienen etiquetas y son operables con teclado.

**Indicaciones para el asistente:** reutilizar el comportamiento `duck` y `pause` existente; no filtrar credenciales al cliente. Verificar el fin del vídeo y cambios rápidos de posición.

## T25. Editor mínimo de revisión

**Carril:** C. Horario: 15:00 a 19:00. Depende de: T14, T15 y T23. Desbloquea: T26.

**Objetivo:** permitir revisar y corregir descripciones generadas antes de la demo.

**Entradas:** segmentos `ad`, tiempos, fotograma representativo y marca `review`.

**Entregable:** vista mínima con imagen, tiempo, texto editable y acción de aprobar o guardar; persistencia de la corrección asociada al vídeo y segmento.

**Criterios de aceptación:** se encuentra un segmento dudoso, se corrige y se conserva tras recargar; la reproducción usa audio coherente con el texto corregido mediante regeneración y ajuste de duración, o marca la corrección como pendiente y evita presentar audio antiguo como aprobado. Los fallos de síntesis no borran el texto.

**Indicaciones para el asistente:** respetar los tiempos del hueco y la política del MVP cuando una frase no cabe; mostrar errores y estado de revisión. No identificar personas por la cara.

## T26. Validación y medición de la demo final

**Carril:** todos. Horario: 17:00 a 20:00. Depende de: T20, T23, T24 y T25. Desbloquea: T27, T28.

**Objetivo:** comprobar calidad, accesibilidad y rendimiento del flujo completo en vídeos catalanes.

**Entradas:** vídeos propios o con licencia abierta, resultados en caché y métricas de los modelos.

**Entregable:** registro reproducible de pruebas y latencias: transcripción, subtítulos, audiodescripción, primer segmento, buffer, saltos, revisión y errores; limitaciones y resultados por vídeo.

**Criterios de aceptación:** al menos un vídeo de 2–3 minutos completa el recorrido; se comprueban sincronización, teclado, interrupciones y recuperación. Se documentan esperas y fallos reales sin afirmar reproducción continua si no se ha medido; se registra la procedencia de los vídeos.

**Indicaciones para el asistente:** probar también sin voz y con diálogo abundante. La revisión humana de calidad y una futura validación con personas ciegas se presentan como tales, sin atribuirles resultados inexistentes.

## T27. Plugin de Chrome opcional

**Carril:** C. Horario: 19:00 a 21:00. Depende de: T22, T24 y T26. Desbloquea: T28. Opcional: empezar solo si el streaming está estable.

**Objetivo:** demostrar un cliente fino reutilizando la sincronización del reproductor.

**Entradas:** vídeo de demo ya procesado, protocolo WebSocket y cliente de reproducción.

**Entregable:** extensión Manifest V3 y pasos para cargarla localmente sobre una página de prueba controlada.

**Criterios de aceptación:** reproduce audiodescripción sincronizada sobre el vídeo de prueba y responde a pausa y salto; no contiene claves y solicita únicamente los permisos necesarios. Si no llega a tiempo, se documenta como pendiente sin bloquear la entrega.

**Indicaciones para el asistente:** no procesar vídeos de terceros ni depender de YouTube para la demo; compartir lógica con el reproductor cuando sea viable.

## T28. Congelación, documentación y entrega

**Carril:** todos. Horario: 21:00 a 24:00. Depende de: T26; T27 solo si se completa.

**Objetivo:** entregar una demo reproducible y explicar con precisión el alcance real.

**Entregable:** README actualizado con instalación, modelos AINA y externos, ejecución, resultados medidos y limitaciones; vídeos de demo en caché; guion, vídeo y presentación de la demo según los requisitos de entrega.

**Criterios de aceptación:** una persona ajena al backend reproduce la demo con las instrucciones; el flujo preparado funciona con la caché según lo comprobado y sus dependencias quedan explícitas. Se ensayan vídeo original catalán, audiodescripción, subtítulos, salto y revisión; no se promete doblaje ni traducción.

**Indicaciones para el asistente:** congelar nuevas funciones en la hora 21 y reservar tiempo para corregir, ensayar y entregar; distinguir funcionalidades opcionales de las terminadas.
