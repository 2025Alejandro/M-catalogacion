# Imagen de la interfaz Streamlit (chat + monitoreo).
# Solo dibuja pantallas: todas las preguntas van a la API Flask (servicio «api») por la red privada de
# Docker. Se abre únicamente en 127.0.0.1:8501 del equipo y no tiene salida a internet (arranque.sh).
# Se relaciona con docker-compose.yml.
FROM python:3.12-slim

# iproute2: arranque.sh lo usa para borrar la ruta hacia internet del contenedor.
RUN apt-get update && apt-get install -y --no-install-recommends iproute2 \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 1000 interfaz

WORKDIR /app/interfaz
ENV PYTHONUNBUFFERED=1 MUESTRAS_DIR=/app/public/muestras

COPY interfaz/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt

COPY public/muestras /app/public/muestras
COPY interfaz/ ./
RUN sed -i 's/\r$//' arranque.sh && chmod 755 arranque.sh

EXPOSE 8501
CMD ["./arranque.sh"]
