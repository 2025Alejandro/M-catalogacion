"""Utilidades de texto, timecode y calendario (traducción de src/chatbot/textoUtils.js).

Qué hace: normaliza español, obtiene raíces con Snowball, mide distancia de edición y convierte
tiempos y fechas sin consultar el reloj del sistema.
Recibe: cadenas, timecodes «HH:MM:SS» o fechas «YYYY-MM-DD».
Devuelve: textos normalizados, raíces, distancias y fechas ISO.
Se relaciona con extraccion.py, recuperacion.py y reglas.py.
El stemmer es el paquete «snowballstemmer» (código generado por el proyecto Snowball), el mismo
algoritmo que «snowball-stemmers» en JavaScript.
"""
from __future__ import annotations

import re
import unicodedata
from functools import lru_cache

import snowballstemmer

_STEMMER = snowballstemmer.stemmer("spanish")
_RE_TOKEN = re.compile(r"[a-z0-9]+")
_RE_MARCAS = re.compile("[̀-ͯ]")


def normalizar(texto: str | None) -> str:
    """Minúsculas y sin acentos. La ñ queda n, como en JavaScript (NFD + quitar marcas)."""
    return _RE_MARCAS.sub("", unicodedata.normalize("NFD", str(texto or "").lower()))


def tokenizar(texto_normalizado: str) -> list[str]:
    return _RE_TOKEN.findall(texto_normalizado)


@lru_cache(maxsize=20000)
def raiz(palabra: str) -> str:
    return _STEMMER.stemWord(palabra)


def raices(texto: str) -> list[str]:
    return [raiz(token) for token in tokenizar(normalizar(texto))]


def distancia_edicion(a: str, b: str) -> int:
    """Levenshtein clásico: inserción, borrado y sustitución cuestan 1."""
    previa = list(range(len(b) + 1))
    for i, ca in enumerate(a, start=1):
        actual = [i] + [0] * len(b)
        for j, cb in enumerate(b, start=1):
            actual[j] = min(previa[j] + 1, actual[j - 1] + 1, previa[j - 1] + (ca != cb))
        previa = actual
    return previa[len(b)]


def tc_a_segundos(timecode: str) -> int:
    horas, minutos, segundos = (int(parte) for parte in timecode.split(":"))
    return horas * 3600 + minutos * 60 + segundos


def dia_semana(anio: int, mes: int, dia: int) -> int:
    """Día de la semana (0 = domingo) con el método de Sakamoto, sin usar el reloj."""
    desplazamientos = [0, 3, 2, 5, 0, 3, 5, 1, 4, 6, 2, 4]
    if mes < 3:
        anio -= 1
    return (anio + anio // 4 - anio // 100 + anio // 400 + desplazamientos[mes - 1] + dia) % 7


def dias_del_mes(anio: int, mes: int) -> int:
    if mes == 2:
        return 29 if (anio % 4 == 0 and anio % 100 != 0) or anio % 400 == 0 else 28
    return 31 if mes in {1, 3, 5, 7, 8, 10, 12} else 30


def fecha_iso(anio: int, mes: int, dia: int) -> str:
    return f"{anio}-{mes:02d}-{dia:02d}"


def sumar_dias_iso(iso: str, delta: int) -> str:
    anio, mes, dia = (int(parte) for parte in iso.split("-"))
    dia += delta
    while dia > dias_del_mes(anio, mes):
        dia -= dias_del_mes(anio, mes)
        mes += 1
        if mes > 12:
            mes, anio = 1, anio + 1
    while dia < 1:
        mes -= 1
        if mes < 1:
            mes, anio = 12, anio - 1
        dia += dias_del_mes(anio, mes)
    return fecha_iso(anio, mes, dia)
