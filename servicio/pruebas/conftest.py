"""Utilidades compartidas de las pruebas de la API y del agente.

Qué hace: arma configuraciones de prueba, un cliente del modelo falso (sin red ni GPU) y
funciones para comprobar respuestas.
Se relaciona con todos los archivos test_*.py. Las pruebas en vivo contra vLLM están en
escenarios_en_vivo.py y no se ejecutan con pytest.
"""
from __future__ import annotations

import dataclasses
import json
import sys
from pathlib import Path

import pytest

RAIZ_SERVICIO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ_SERVICIO))

from catalogacion.cliente_modelo import ErrorModelo, RespuestaModelo  # noqa: E402
from catalogacion.config import cargar_config  # noqa: E402
from catalogacion.texto import normalizar  # noqa: E402

CARPETA = Path(__file__).resolve().parent


def configuracion(**cambios):
    base = cargar_config()
    valores = {"monitoreo_gpu": False, "api_clave": "clave-de-prueba", **cambios}
    return dataclasses.replace(base, **valores)


def ruta_datos(nombre: str) -> Path:
    carpeta = cargar_config().datos_dir
    if (carpeta / nombre).exists():
        return carpeta / nombre
    return RAIZ_SERVICIO.parent / "src" / "tests" / nombre


def cargar_json(ruta: Path):
    return json.loads(ruta.read_text(encoding="utf-8"))


def contiene(texto: str, fragmento: str) -> bool:
    return normalizar(fragmento) in normalizar(texto)


class ClienteFalso:
    """Responde con guiones fijos. Cada elemento de «respuestas» es texto o una excepción."""

    def __init__(self, respuestas=None, por_defecto: str = "Resumen breve de los registros entregados.") -> None:
        self.respuestas = list(respuestas or [])
        self.por_defecto = por_defecto
        self.llamadas: list[dict] = []

    def generar(self, mensajes, max_tokens, esquema_json=None, timeout=None):
        self.llamadas.append({"mensajes": mensajes, "esquema": esquema_json, "timeout": timeout})
        salida = self.respuestas.pop(0) if self.respuestas else self.por_defecto
        if isinstance(salida, Exception):
            raise salida
        if isinstance(salida, dict):
            salida = json.dumps(salida, ensure_ascii=False)
        return RespuestaModelo(texto=salida, tokens_entrada=120, tokens_salida=30, latencia_s=0.5, modelo="gemma-falso")

    def modelos(self, timeout=3.0):
        return [{"id": "gemma-falso", "max_model_len": 4096}]

    def metricas_prometheus(self, timeout=3.0):
        return "vllm:num_requests_running{model_name=\"x\"} 0.0\nvllm:prompt_tokens_total{model_name=\"x\"} 240.0\n"


@pytest.fixture
def error_conexion():
    return ErrorModelo("conexion", "El servidor del modelo no está disponible.")


@pytest.fixture
def error_timeout():
    return ErrorModelo("timeout", "El modelo no respondió en 1 s.")
