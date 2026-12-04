# Resultados de la fase final: migración a vLLM + Gemma 3

Fecha de ejecución: 3 de diciembre de 2026. Todas las cifras salen de los archivos de esta carpeta (`vivo/*.json`, `02_log_vllm_arranque.txt`, `03_pytest.txt`). No hay valores estimados.

## Dónde corrió el modelo

| Elemento | Valor medido |
|---|---|
| Equipo | PC local con Windows 11 + Docker Desktop (WSL2). No se alquiló GPU. |
| GPU | NVIDIA GeForce RTX 5080, 16 303 MiB de VRAM, controlador 617.42 |
| Servidor | Imagen oficial `vllm/vllm-openai:v0.34.0` (motor V1) |
| Modelo | `RedHatAI/gemma-3-12b-it-quantized.w4a16`: Gemma 3 12B-it cuantizado a 4 bits (W4A16, compressed-tensors), servido como `gemma-3-12b-it` |
| Por qué W4A16 | La sección 3.3 del plan indica 12B cuantizado para 16 a 24 GB. El 12B oficial en 16 bits (unos 24 GB de pesos) no cabe en 16 GB. |
| Pesos en VRAM | 7,84 GiB (log de arranque) |
| Caché KV | 2,9 GiB, 7 581 tokens, concurrencia máxima 1,85× con 4 096 tokens por petición |
| Contexto máximo | 4 096 tokens; `gpu-memory-utilization` 0,80; `max-num-seqs` 4 |
| Arranque | 92,6 s de inicialización del motor (incluye 18 s de compilación) |
| Sin conexión | `HF_HUB_OFFLINE=1`: el log muestra que vLLM sustituyó el ID del modelo por la ruta local del volumen `modelos_hf` |

La VRAM total ocupada en el equipo durante las pruebas fue de unos 14,4 a 14,7 GB. Esa cifra incluye unos 2,2 GB que ya usaban el escritorio y otras aplicaciones antes de arrancar vLLM.

## Etapas y compuertas

| Etapa | Prueba de salida | Resultado |
|---|---|---|
| 0. Línea base | La app actual responde las preguntas de referencia | Jest 50/50 (`00_jest_linea_base.txt`). Etiqueta local `v0.2-linea-base` |
| 1. Equipo | GPU visible y modelo en disco | GPU visible dentro de Docker; modelo descargado (9,8 GB, `01_descarga_modelo.txt`) |
| 2. Servir el modelo | Responde una pregunta y el log muestra el modelo | `02_prueba_directa_vllm.json` (27 tokens de entrada, 32 de salida) y `02_log_vllm_arranque.txt` |
| 3. Cliente único | La pregunta responde por Flask con tokens | `catalogacion/cliente_modelo.py`; tokens en cada respuesta de `/api/chat` |
| 4. Chat conectado | 10 preguntas de referencia sin errores y con IDs válidos | 10/10 (tabla siguiente) |
| 5. Agente e imagen | Escenarios de la sección 7, incluida la imagen | P1 a P10 y P12 aprobadas (P11 no aplica: despliegue solo local) |
| 6. Monitoreo y pruebas | Pruebas ejecutadas y evidencias guardadas | Esta carpeta y `capturas/` |
| 7. Demostración y video | Demostración en el equipo local | Por decisión del proyecto no hay URL pública: todo se ejecuta y se muestra en 127.0.0.1:8501. **Falta grabar el video** |

## Chatbot: 10 preguntas de referencia (modelo encendido)

Fuente: `vivo/referencia.json`.

| Métrica | Valor |
|---|---|
| Respondidas correctamente (intención y datos esperados) | 100 % (10/10) |
| Respuestas con IDs válidos del catálogo | 100 % (10/10) |
| Consultas que llamaron al modelo | 3 de 10 (las demás se resolvieron con reglas, como prevé el plan) |
| Latencia media por consulta | 0,239 s |
| Tokens medios por consulta (entrada + salida) | 147,5 |

## Pruebas funcionales P1 a P12

Fuente: `vivo/escenarios.json`, `vivo/p7_modelo_apagado.json`, `vivo/p12_desconexion.json` y la suite pytest.

| ID | Escenario | Resultado | Evidencia y observaciones |
|---|---|---|---|
| P1 | Búsqueda por ID válido | Aprobada | Ficha de NT20045 y «Resumen del modelo». 429 tokens de entrada, 63 de salida, 0,75 s |
| P2 | ID que no existe (EN99999) | Aprobada | «El ID EN99999 no existe en el catálogo…». No llama al modelo |
| P3 | Pregunta abierta de contenido | Aprobada | EN10388 con su fragmento 00:03:10 y redacción del modelo |
| P4 | Fragmento por tiempo | Aprobada | NT20045 · 00:21:48 «No habrá aumento en la tarifa…» |
| P5 | Consulta con imagen | Aprobada | Clase «conferencia de prensa», confianza 93 %, materiales NT20045 y NT20150. **El clasificador visual sigue en modo simulado** (ver abajo) |
| P6 | Fuera de alcance | Aprobada | Rechazo amable, 0 tokens: no se llamó al modelo |
| P7 | Modelo apagado | Aprobada | Con el contenedor `vllm` detenido: aviso «El modelo local no está disponible…» y respuesta de reglas |
| P8 | Tiempo límite excedido | Aprobada | Pregunta de 990 caracteres con límite de 0,5 s: aviso de tiempo agotado y respuesta en 1,03 s, sin bloqueo |
| P9 | ID inventado por el modelo | Aprobada | Se obligó al modelo a escribir «ZZ77777 … 00:59:59»: el controlador lo descartó y registró `cita_inventada`; un plan con `XX12345` y tiempo `99:99` registró `id_inventado` y `timecode_invalido` |
| P10 | API Flask: errores | Aprobada | Sin clave 401, petición vacía 400, mensaje vacío 400, mensaje de 5 000 caracteres 413 |
| P11 | URL pública | No aplica | Decisión del proyecto: ejecución 100 % local en contenedores, sin túnel ni interfaz en la nube. Nada se expone fuera del equipo |
| P12 | Prueba de desconexión | Aprobada, con alcance limitado | Con la configuración definitiva, ningún contenedor tiene ruta a internet: `vllm` y `api` están solo en la red interna `privada` y la interfaz borra su ruta al arrancar. Ni IPs externas ni nombres de internet responden; solo 127.0.0.1:8501 está abierto, y no desde la red local (`vivo/aislamiento_red.json`). En esas condiciones el chat respondió con redacción del modelo (429 tokens de entrada, 66 de salida, `vivo/p12_desconexion.json`) y las 10 preguntas de referencia siguieron al 100 % (`vivo/referencia_red_aislada.json`). **No se apagó el internet de todo el equipo**; para el video conviene repetirla apagando el Wi-Fi o el cable |

Prueba adicional de planeación: «Quiero ver qué tienen del temporal que dejó calles anegadas». Las reglas no reconocen la consulta. El modelo planeó `buscar_por_tema` con los términos «lluvias» e «inundaciones», el controlador validó el plan y las reglas devolvieron EN10388. Fueron 1 124 tokens de entrada y 126 de salida, en 1,6 s.

Suite automática sin GPU: **77 pruebas aprobadas** (`03_pytest.txt`). Incluye las 13 conversaciones del Avance 1 en Python, la paridad del SVM con `paridad.json`, las 10 preguntas de referencia, los escenarios P1 a P10 con un cliente del modelo falso, 13 pruebas de la bajada por inactividad con un reloj simulado y 2 de la secuencia de suspensión (niveles 1 y 2). Jest de la maqueta React: 50/50.

## Sección 6.4: tabla de medición

Fuente: `vivo/medicion_6_4.json`. La VRAM se midió con nvidia-smi cada segundo, más una lectura al inicio y otra al fin de cada consulta.

| Consulta | Tokens de entrada | Tokens de salida | Latencia total | VRAM antes | Pico de VRAM | Pico de utilización de GPU |
|---|---|---|---|---|---|---|
| Corta (por ID): «¿De qué trata el NT20045?» | 428 | 63 | 0,95 s | 14 709 MiB | 14 709 MiB | 99 % |
| Larga (resumen) | 440 | 66 | 0,995 s | 14 709 MiB | 14 709 MiB | 99 % |
| Con imagen | 505 | 63 | 0,898 s | 14 709 MiB | 14 710 MiB | 99 % |

La VRAM casi no cambia entre consultas. Así lo describe la sección 6.2: vLLM reserva los pesos y la caché KV al arrancar. Una consulta corta que se resuelve solo con reglas («¿Qué es el material NT20045?») usa 0 tokens y tarda 0,03 s.

Capturas obligatorias: `capturas/04_monitoreo_gpu_y_ejecucion_local.jpg` (gráfica de demanda de GPU con las consultas marcadas y la tarjeta «Ejecución 100 % local») y `capturas/05_monitoreo_prometheus_y_consultas.jpg`.

## Bajada del modelo por inactividad

Si el chat pasa 10 minutos sin mensajes, la API baja el modelo de la GPU con el modo suspensión de vLLM. El siguiente mensaje lo vuelve a subir, y desde ahí queda arriba otros 10 minutos. Cada mensaje del chat reinicia la cuenta, incluso uno que se resuelva solo con reglas; leer la página de monitoreo no cuenta.

### Nivel 2 (configuración actual)

Con el nivel 1, los pesos (unos 8 GB) quedaban copiados en la RAM del equipo mientras el modelo estaba abajo, y WSL llegaba a ocupar casi toda su memoria. Por eso se cambió al nivel 2: al bajar se borran los pesos y la caché KV, y al subir vLLM relee los pesos del disco local. Además, `%USERPROFILE%\.wslconfig` fija el tope de WSL en 16 GB (`memory=16GB`) y devuelve a Windows la caché sin uso (`autoMemoryReclaim=gradual`).

Prueba en vivo con un plazo de 60 s (`vivo/inactividad_60s.json`): pasó los 9 controles.

| Paso | Resultado medido |
|---|---|
| Sin chat: bajada | A los 65,1 s sin mensajes; VRAM de 14 209 a 2 109 MiB |
| Mensaje con el modelo abajo | Respondido en 8,26 s con «Resumen del modelo»; 7,03 s fueron la espera de la subida. Sin aviso |
| Después de ese mensaje | Arriba (14 207 MiB); volvió a bajar a los 65,1 s sin chat |
| Duración de cada cambio (medida aparte) | Bajar: 0,47 s. Subir y releer los pesos: 6,96 s; la primera respuesta después fue correcta |
| Memoria del proceso vLLM | 4,15 GiB arriba y abajo. Con el nivel 1 se sumaban unos 8 GB de pesos en RAM con el modelo abajo |
| Caché de archivos del modelo | Sube a unos 9,8 GB justo después de releer los pesos y WSL la devuelve a Windows poco a poco (unos 1,5 GB cada 30 s en reposo) |

### Nivel 1 (configuración anterior)

Prueba en vivo con el plazo real de 600 s (`vivo/inactividad_600s_nivel1.json`, eventos en `vivo/eventos_modelo.jsonl`):

| Paso | Resultado medido |
|---|---|
| Mensaje con el modelo arriba | 62 tokens de salida |
| Sin chat: bajada | A los 606 s sin mensajes; nunca antes de 600 s. El vigilante revisa cada 5 s |
| VRAM del equipo | 13 272 MiB con el modelo arriba y 2 249 MiB abajo (reposo del escritorio) |
| Con el modelo abajo, 15 s leyendo monitoreo | Sigue abajo |
| Mensaje con el modelo abajo | Respondido en 2,98 s con «Resumen del modelo»; 2,0 s fueron la espera de la subida. Sin aviso |
| Después de ese mensaje | Arriba, con la VRAM otra vez en 13 275 MiB; volvió a bajar a los 606 s sin chat |
| Duración de cada cambio | Bajar: 1,3 a 1,5 s. Subir: 2,1 a 2,2 s |

Antes se repitió el ciclo con un plazo de 60 s (`vivo/inactividad_60s_nivel1.json`) y pasó los mismos 9 controles. Además, un mensaje que solo usa reglas se respondió en 0,35 s sin esperar, y el modelo terminó de subir en segundo plano 2,4 s después.

## Prueba de carga ligera

Fuente: `vivo/carga_ligera.json`. Misma consulta de resumen enviada a la vez desde sesiones distintas.

| Consultas simultáneas | Latencias | Pico de caché KV | Rechazos 429 |
|---|---|---|---|
| 1 | 0,99 s | 4,86 % | 0 |
| 2 | 1,08 s y 1,08 s | 6,08 % | 0 |
| 3 | 1,05, 1,05 y 1,06 s | 7,29 % | 0 |

Con 3 usuarios simultáneos el sistema sigue siendo usable en esta GPU. Un primer intento dio latencias de 11 a 26 s con 3 consultas. La causa fue el límite de peticiones de la propia API (30 por minuto por IP), no la GPU. Por eso la prueba se repitió con la ventana vacía y cuenta aparte los rechazos 429.

## Métricas de clasificación

- **Intenciones (Avance 2, SVM, prueba independiente):** exactitud 0,784 y F1 macro 0,774 (`ml/resultados_texto/metricas_texto.json`). El plan cita 0,794 y 0,789, pero esas cifras no coinciden con el archivo de métricas. 0,789 es la *precisión* macro, no el F1. Aquí se reportan las del archivo.
- **Visual (ResNet50):** sin cifras. El entrenamiento en Colab no se ha hecho y `src/data/prediccionesVisual.json` sigue en `modo: "simulado"`. La interfaz lo indica en cada respuesta con imagen.

## Verificación «100 % local» (sección 6.3)

| Punto | Estado |
|---|---|
| Nada se publica fuera del equipo | Único puerto abierto: `127.0.0.1:8501` (interfaz). La API y vLLM no tienen puertos en el equipo. No hay túnel ni interfaz en la nube |
| El servidor del modelo no tiene salida a internet | `vllm` y `api` están solo en la red interna `privada` (`internal: true`), sin puerta de enlace |
| La interfaz no tiene salida a internet | `interfaz/arranque.sh` borra la ruta por defecto al arrancar y Streamlit corre sin privilegios. La página de monitoreo lo comprueba en vivo |
| Nombres de internet no resolubles | DNS de `vllm`, `api` e `interfaz` apuntado a 127.0.0.1 |
| Ninguna clave de proveedores externos | Comprobado por la API (variables de entorno) y en el repositorio |
| Modelo cargado sin conexión | `HF_HUB_OFFLINE=1` y `TRANSFORMERS_OFFLINE=1`; confirmado en el log |
| Sin estadísticas de uso | vLLM: `VLLM_NO_USAGE_STATS=1`, `DO_NOT_TRACK=1`. Streamlit: `gatherUsageStats = false` |
| Prueba de desconexión | Aprobada a nivel de contenedores (ver P12 y `vivo/aislamiento_red.json`) |
