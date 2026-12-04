# Catalogación

Maqueta web de un asistente conversacional para consultar un acervo histórico de noticias. Periodistas, editores y archivistas pueden preguntar por un material (su ficha, de qué trata, quién aparece, qué se dice y en qué minuto) o buscar por tema, frase, persona, fecha y tipo.

El catálogo es ficticio. La interfaz lo dice en un banner fijo.

## Fase final: vLLM + Gemma 3 (local)

El chat ya no depende de respuestas simuladas. El modelo de lenguaje es **Gemma 3 12B-it cuantizado a 4 bits (W4A16)**, servido con **vLLM** en la GPU del equipo, con una API compatible con OpenAI. Todo corre en este equipo, dentro de contenedores: no se usa ninguna API en la nube, nada se publica fuera del equipo y los contenedores no tienen salida a internet. Las secciones siguientes («Por qué el modelo es simulado», «Avance 2») describen la maqueta React, que sigue en el repositorio como línea base (etiqueta `v0.2-linea-base`).

```
Navegador ──127.0.0.1:8501──▶ Streamlit (interfaz/) ──HTTP + X-API-Key──▶ API Flask (servicio/api) ──▶ agente híbrido (servicio/catalogacion)
                                chat + monitoreo          red interna       clave, CORS, límite          ├─ extracción + recuperación del catálogo
                                                                            ├─ SVM del Avance 2 + reglas del Avance 1 (primer filtro)
                                                                            ├─ clasificador visual (predicciones del Avance 2)
                                                                            ├─ cliente_modelo.py: ÚNICA puerta al modelo ──▶ vLLM :8000 (red interna)
                                                                            ├─ validación de IDs y timecodes antes de mostrar
                                                                            └─ monitoreo: tokens, nvidia-smi cada 1 s, métricas Prometheus de vLLM
```

Cómo decide el agente:

- **Confianza alta** (reglas y SVM coinciden): responde con las plantillas del catálogo, sin llamar al modelo. En resumen, búsqueda por tema, frase, relacionados e imagen, el modelo añade un «Resumen del modelo» breve.
- **Consulta abierta o en desacuerdo:** el modelo **planea** y devuelve un JSON `{accion, id, tiempo, terminos, frase}` con salida guiada. El controlador valida acción, ID y timecode contra el catálogo, descarta y registra lo inventado, y ejecuta el plan con las reglas.
- **Modelo apagado o tiempo agotado:** avisa y entrega la respuesta de reglas.
- **Fuera de alcance:** rechazo amable sin llamar al modelo.

### Ejecutar

Hace falta Docker Desktop con GPU NVIDIA (WSL2). Pasos:

1. Copia `.env.example` a `.env` y genera una `API_CLAVE` aleatoria.
2. Preparación, una sola vez: descarga el modelo al volumen `modelos_hf` (no pide token). Es el único paso que usa internet, junto con construir las imágenes (`--build` instala los paquetes de Python). Usar Gemma implica aceptar los Términos de uso de Gemma de Google.

```powershell
docker volume create modelos_hf
```

```powershell
docker run --rm -v modelos_hf:/hf -e HF_HOME=/hf python:3.12-slim sh -c "pip install -q huggingface_hub && hf download RedHatAI/gemma-3-12b-it-quantized.w4a16 --exclude '*.md'"
```

3. Levanta los servicios:

```powershell
docker compose up -d --build vllm api interfaz
```

- Chat y monitoreo: http://127.0.0.1:8501 (la página «Monitoreo» está en el menú lateral). Es el único puerto que se abre, y solo en este equipo.
- La API y vLLM no tienen puertos en el equipo: solo se ven entre contenedores, por la red interna `privada`. El arranque de vLLM tarda unos 2 minutos. Para consultar la API a mano: `docker compose exec api python -c "import requests; print(requests.get('http://127.0.0.1:5000/api/salud').json())"`.

**Aislamiento de red.** Mientras corren, los contenedores no pueden salir del equipo:

- `vllm` y `api` están solo en la red interna `privada` (`internal: true`), que no tiene puerta de enlace hacia fuera.
- `interfaz` necesita una segunda red para publicar 127.0.0.1:8501. Al arrancar, `interfaz/arranque.sh` borra su ruta hacia internet y comprueba que no quede ninguna; si no lo logra, la interfaz no arranca. Después Streamlit corre sin privilegios, así que no puede volver a crear la ruta.
- El DNS de los tres servicios apunta a 127.0.0.1: los nombres de internet no se resuelven.
- vLLM carga el modelo sin conexión (`HF_HUB_OFFLINE=1`) y no envía estadísticas de uso. Streamlit tampoco (`gatherUsageStats = false`).
- `pruebas_api`, `test` y `ml` corren sin red (`network_mode: none`). La maqueta React (`web`) solo se publica en 127.0.0.1:3000.
- La tarjeta «Ejecución 100 % local» de la página de monitoreo comprueba en vivo que la API y la interfaz no tienen ruta a internet.

**Bajada del modelo por inactividad.** Si el chat pasa 10 minutos sin mensajes, la API baja el modelo de la GPU y la VRAM vuelve a reposo (de unos 13,3 GB a unos 2,2 GB en la RTX 5080). El siguiente mensaje lo vuelve a subir en unos 7 segundos, y desde ahí queda arriba otros 10 minutos; cada mensaje reinicia la cuenta.

- **Qué cuenta como actividad:** cada mensaje del chat, aunque se resuelva solo con reglas. Ese mensaje se responde de inmediato y el modelo sube en segundo plano. Leer la página de monitoreo no cuenta.
- **Si el mensaje necesita el modelo:** espera a que termine de subir (como máximo `TIMEOUT_SUBIDA_MODELO`, 60 s). Si no sube a tiempo, responde con reglas y un aviso.
- **Cómo se baja:** con el modo suspensión de vLLM (`--enable-sleep-mode`, nivel 2). Se borran los pesos y la caché KV de la GPU sin dejar copia en la RAM; al subir, vLLM relee los pesos del disco local (`/models`). No se descarga nada ni se reinicia el contenedor.
- **Configuración:** el plazo es `MODELO_INACTIVIDAD_S` en `.env` (600 por omisión; 0 lo desactiva). `NIVEL_SUSPENSION_MODELO=1` guarda los pesos en la RAM del equipo (unos 8 GB más) a cambio de subir en unos 2 s.
- **RAM de WSL:** `%USERPROFILE%\.wslconfig` limita WSL (y con él Docker) a 16 GB (`memory=16GB`) y devuelve a Windows la caché que ya no usa (`autoMemoryReclaim`). Cambiarlo requiere `wsl --shutdown`.
- **Seguimiento:** la página de monitoreo muestra el estado («arriba · se baja en m:ss» o «abajo») y la lista de bajadas y subidas con la VRAM antes y después. Las mismas bajadas y subidas se guardan en `registros/eventos_modelo.jsonl`.

**Bandera de retroceso.** Con `MODO_MODELO=simulado` en `.env`, `docker compose up -d api` deja solo reglas, sin modelo y sin tocar la interfaz. Con `PLANEACION_ACTIVA=false` se desactiva solo la planeación.

### Pruebas

Sin GPU (77 pruebas: paridad con el Avance 1, paridad del SVM, 10 preguntas de referencia, P1 a P10 con un modelo falso, API y bajada por inactividad con un reloj simulado):

```powershell
docker compose run --rm pruebas_api
```

En vivo, con vLLM encendido (los modos son `referencia`, `escenarios`, `medicion`, `carga`, `apagado`, `inactividad` y `desconexion`; este último comprueba la tabla de rutas del contenedor sin intentar ninguna conexión hacia fuera):

```powershell
docker compose exec api python pruebas/escenarios_en_vivo.py escenarios
```

Los resultados se guardan en `registros/vivo/`. Las evidencias de la entrega y las tablas de P1 a P12, de la sección 6.4 y de la carga están en [evidencias/final/RESULTADOS.md](evidencias/final/RESULTADOS.md).

### Demostración (etapa 7)

La demostración se hace en este equipo, en http://127.0.0.1:8501. No hay URL pública, túnel ni interfaz en la nube: el proyecto no se expone fuera del equipo. Para el video conviene repetir la prueba de desconexión con el internet del equipo apagado (Wi-Fi o cable) y mostrar que el chat sigue respondiendo con el modelo.

## Por qué el modelo es simulado (maqueta React, Avance 1 y 2)

El diseño real usa un modelo de lenguaje: recibe la pregunta junto con los registros recuperados, detecta la intención y redacta la respuesta. No es un chatbot de frases fijas elegidas a mano en la interfaz.

En esta etapa no hay hardware para desplegar un modelo. Por eso la capa del modelo es un reemplazo determinista, sin red y sin IA, con el mismo contrato de entrada y salida que tendría el modelo real. Así se puede ver y probar el flujo completo. El programa no debe presentarse como inteligencia artificial.

## Diseño teórico con LM Studio o Hermes

`src/config.js` exporta `CONFIG.MODO_MODELO`. El valor por defecto es `simulado`.

Si en el futuro hubiera un equipo capaz de cargar un modelo, se cambiaría a `lmstudio`. `src/chatbot/adaptadorLMStudio.js` enviaría un POST a `http://localhost:1234/v1/chat/completions` (API compatible con OpenAI). Hermes se usaría cargándolo en LM Studio o en otro servidor con esa misma API, sin cambiar el código del orquestador. La temperatura prevista es `0.1`.

Ese adaptador no está probado: no hay hardware para ejecutarlo y las pruebas automáticas no lo llaman. Si la petición fallara, el orquestador volvería al modelo simulado y lo avisaría en el panel «Cómo respondió».

## Instalación y ejecución

Hace falta Docker Desktop en ejecución. No hace falta Node en Windows: Create React App, las dependencias, Jest y el servidor corren dentro de la imagen `node:20-bookworm`.

El paquete npm se llama `catalogacion` en minúsculas porque npm no acepta mayúsculas en el nombre. La carpeta del proyecto es `Catalogacion`.

Desde esta carpeta:

```powershell
docker compose build
docker compose up web
```

La interfaz queda en http://localhost:3000.

Pruebas (13 conversaciones, 15 turnos) y build de producción:

```powershell
docker compose run --rm test
docker compose run --rm web npm run build
```

`test` equivale a `CI=true npm test -- --watchAll=false`.

## Estructura

```
Catalogacion/
  Dockerfile
  docker-compose.yml
  src/
    config.js
    data/baseConocimiento.json
    chatbot/
      textoUtils.js
      extraccionDatos.js
      recuperacion.js
      modeloSimulado.js
      adaptadorLMStudio.js
      validacion.js
      gestorConversacion.js
      chatbot.js
    components/
    hooks/useChatbot.js
    tests/
      conversaciones.test.js
      casosPrueba.json
    App.js
    App.css
    index.js
```

## Flujo de consulta

Cada mensaje pasa por `Chatbot.responder`:

1. `extraerDatos` saca ID, timecode, tipo, rango, año, términos y frase. Las fechas salen de `referencia.fechaReferencia` (`2026-10-25`), no del reloj.
2. `recuperar` busca en un índice de raíces: por ID, por el último material, por términos, por frase, por filtro y por etiquetas compartidas.
3. Se arma un paquete (mensaje, historial de 4 turnos, datos, registros, instrucciones, catálogo, estados, plantillas e intenciones) y se llama a `generar`.
4. El modelo simulado puntúa las frases del JSON (fuerte 3, clave 1, umbral 2, bono de ID 2, bono de timecode 4). En empate gana la primera intención del archivo. La respuesta sale solo de las plantillas.
5. `validarRespuesta` rechaza IDs o timecodes que no existan. Si no hay intención o la validación falla, se usa el texto de respaldo.
6. El diagnóstico queda en memoria para el panel «Cómo respondió». No hay `localStorage`.

## Cómo agregar una intención o un registro

Todo está en `src/data/baseConocimiento.json`.

Intención nueva: añadir una clave dentro de `intenciones`, antes de `cortesia` si debe poder ganar un empate por estar antes. `fuertes` y `claves` van sin acentos. Cada frase fuerte pesa `3 × cantidad de raíces` y cada clave `1 × cantidad de raíces`. Hace falta una plantilla en `plantillas` y un caso en `modeloSimulado.js` que la rellene. No inventar textos fuera de ese archivo.

Registro nuevo: una clave con forma de ID (2 o 3 letras y de 4 a 6 números) dentro de `catalogo_demo`, con el mismo esquema que los demás (título, tipo, estado, duración, ingreso, etiquetas, resumen, fragmentos, personas, lugares, elementos visuales y `palabras_relacionadas`). Esas palabras simulan la relación de significado que haría un modelo real. Solo los materiales ya analizados (`completado` y `pendiente_revision`) las llevan.

## Ajustes de palabras clave

No hubo. El stemmer de `snowball-stemmers` resolvió los 15 turnos sin cambiar `palabras_relacionadas`, las plantillas, el catálogo ni los casos de prueba.

## Limitaciones

El modelo simulado solo entiende lo que está descrito en el JSON. No es IA, no parafrasea con libertad y no consulta nada fuera del catálogo de demostración. El catálogo es ficticio. El adaptador de LM Studio queda escrito y desactivado.

## Avance 2

Se añadió un clasificador de intenciones (TF-IDF y SVM lineal) entrenado en Python con NLTK Snowball y exportado a JSON para calcularlo en el navegador. El detector por reglas del Avance 1 sigue disponible: `CONFIG.DETECTOR_INTENCION` vale `reglas` porque dos turnos de la suite original cambian de etiqueta con el SVM. Las pruebas nuevas activan `clasificador`.

También hay un componente visual. La CNN (ResNet50) no se entrenó aquí: no hay GPU en este entorno y no se inventan sus métricas. La interfaz muestra 12 imágenes sintéticas rotuladas «MUESTRA SIMULADA» y predicciones con `modo: "simulado"`. El entrenamiento real está en `ml/Avance2_Colab.ipynb` y `ml/visual/INSTRUCCIONES_COLAB.md`.

### Reproducir el texto

```powershell
docker compose build ml
docker compose run --rm ml python generar_dataset_intenciones.py
docker compose run --rm ml python preprocesamiento.py
docker compose run --rm ml python clasificador_intenciones.py
docker compose run --rm ml python exportar_modelo_js.py
docker compose run --rm ml python ablacion_preprocesamiento.py
```

`STEMMER_USADO` en esas salidas es `NLTK SnowballStemmer('spanish')`.

### Resultados reales de texto

Salen de `ml/resultados_texto/metricas_texto.json` (1.084 frases, 875 de entrenamiento, 209 de prueba por plantilla, 102 independientes, 17 clases).

| Modelo | Prueba por plantilla | Prueba independiente |
|---|---|---|
| Naive Bayes | accuracy 0.694, F1 macro 0.686 | accuracy 0.804, F1 macro 0.783 |
| SVM | accuracy 0.708, F1 macro 0.694 | accuracy 0.784, F1 macro 0.774 |

Validación cruzada del SVM: F1 macro 0.959 ± 0.016. La del Naive Bayes: 0.954 ± 0.011. Es optimista porque repite estructuras de plantilla.

### Qué es simulado

- El modelo de lenguaje sigue siendo el de plantillas.
- El clasificador visual de la interfaz es simulado hasta que se copie un `prediccionesVisual.json` con `modo: "real"` producido en Colab.
- No hay accuracy, precision, recall ni F1 de la CNN en este repositorio.

