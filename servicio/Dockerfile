# Imagen de la API Flask (agente, clasificadores, cliente único del modelo y monitoreo).
# Recibe el código de servicio/ y los datos de src/data/ (los mismos que usa la maqueta React).
# No contiene ningún modelo de lenguaje: el modelo lo sirve el contenedor «vllm».
# Se relaciona con docker-compose.yml (servicios api y pruebas_api).
FROM python:3.12-slim

WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 DATOS_DIR=/app/datos REGISTROS_DIR=/app/registros

COPY servicio/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt

COPY src/data/baseConocimiento.json src/data/modeloIntenciones.json src/data/prediccionesVisual.json src/data/paridad.json ./datos/
COPY src/tests/casosPrueba.json ./datos/
COPY servicio/ ./

EXPOSE 5000
# Un proceso con varios hilos: las sesiones, el registro de consultas y el muestreador de GPU viven en memoria.
CMD ["gunicorn", "--bind", "0.0.0.0:5000", "--workers", "1", "--threads", "8", "--timeout", "120", "api.app:crear_app_gunicorn()"]
