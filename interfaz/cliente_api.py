"""Cliente HTTP de la interfaz Streamlit hacia la API Flask.

Qué hace: lee la dirección y la clave de la API (variables de entorno del contenedor) y ofrece
funciones pequeñas para el chat y el monitoreo. La interfaz nunca habla con el modelo: solo dibuja
pantallas con lo que devuelve la API por la red privada de Docker.
Recibe: API_URL y API_CLAVE.
Devuelve: diccionarios JSON o lanza ErrorAPI con un mensaje legible.
Se relaciona con Inicio.py y pages/1_Monitoreo.py.
"""
from __future__ import annotations

import os
from pathlib import Path

import requests


class ErrorAPI(Exception):
    pass


API_URL = os.environ.get("API_URL", "http://api:5000").rstrip("/")
API_CLAVE = os.environ.get("API_CLAVE", "")


def sin_ruta_a_internet() -> bool | None:
    """True si este contenedor no tiene ruta por defecto (no puede salir del equipo)."""
    try:
        lineas = Path("/proc/net/route").read_text().splitlines()[1:]
    except OSError:
        return None
    return not any(linea.split()[1] == "00000000" for linea in lineas if len(linea.split()) > 1)
CARPETA_MUESTRAS = Path(os.environ.get("MUESTRAS_DIR", Path(__file__).resolve().parents[1] / "public" / "muestras"))


def _pedir(metodo: str, ruta: str, timeout: float = 90, **kwargs) -> dict | list:
    try:
        respuesta = requests.request(metodo, f"{API_URL}{ruta}", headers={"X-API-Key": API_CLAVE},
                                     timeout=timeout, **kwargs)
    except requests.RequestException as error:
        raise ErrorAPI(f"No se pudo contactar la API en {API_URL}: {error.__class__.__name__}.") from error
    try:
        cuerpo = respuesta.json()
    except ValueError as error:
        raise ErrorAPI(f"La API respondió {respuesta.status_code} sin JSON.") from error
    if respuesta.status_code >= 400:
        raise ErrorAPI(f"{respuesta.status_code}: {cuerpo.get('error', 'error desconocido')}")
    return cuerpo


def salud() -> dict:
    return _pedir("GET", "/api/salud", timeout=10)


def chat(mensaje: str, sesion: str, imagen_id: str | None = None) -> dict:
    return _pedir("POST", "/api/chat", json={"mensaje": mensaje, "sesion": sesion, "imagen_id": imagen_id})


def reiniciar(sesion: str) -> dict:
    return _pedir("POST", "/api/sesion/reiniciar", json={"sesion": sesion}, timeout=10)


def muestras() -> list:
    return _pedir("GET", "/api/muestras", timeout=10)


def monitoreo_resumen() -> dict:
    return _pedir("GET", "/api/monitoreo/resumen", timeout=10)


def monitoreo_gpu(segundos: int) -> dict:
    return _pedir("GET", f"/api/monitoreo/gpu?segundos={segundos}", timeout=10)


def monitoreo_consultas(n: int = 50) -> dict:
    return _pedir("GET", f"/api/monitoreo/consultas?n={n}", timeout=10)
