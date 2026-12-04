"""Carga de los datos compartidos con la maqueta React.

Qué hace: lee una sola vez baseConocimiento.json (catálogo ficticio, intenciones, plantillas),
modeloIntenciones.json (SVM exportado) y prediccionesVisual.json (clasificador visual).
Recibe: la carpeta DATOS_DIR (por defecto src/data del repositorio).
Devuelve: diccionarios de solo lectura por convención.
Se relaciona con todos los módulos del motor. No hay copia de los datos: React y Python usan
los mismos archivos.
"""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

from .config import CONFIG


def _leer(nombre: str, carpeta: Path | None = None) -> dict:
    ruta = (carpeta or CONFIG.datos_dir) / nombre
    return json.loads(ruta.read_text(encoding="utf-8"))


@lru_cache(maxsize=1)
def base() -> dict:
    return _leer("baseConocimiento.json")


@lru_cache(maxsize=1)
def modelo_intenciones() -> dict:
    return _leer("modeloIntenciones.json")


@lru_cache(maxsize=1)
def predicciones_visual() -> dict:
    return _leer("prediccionesVisual.json")


def catalogo() -> dict:
    return base()["catalogo_demo"]
