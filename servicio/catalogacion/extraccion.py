"""Extracción de datos de la consulta (traducción de src/chatbot/extraccionDatos.js).

Qué hace: saca ID, timecode, tipo, rango de fechas, año, términos de búsqueda y frase citada.
Recibe: el texto tal como lo escribió el usuario.
Devuelve: un diccionario con las mismas claves que el objeto de JavaScript.
Se relaciona con texto.py, datos.py, recuperacion.py y reglas.py.
Las fechas salen de referencia.fechaReferencia (2026-10-25), nunca del reloj.
"""
from __future__ import annotations

import re

from . import datos as fuente
from .texto import (dia_semana, dias_del_mes, fecha_iso, normalizar, raiz, sumar_dias_iso,
                    tokenizar)

MARCAS_FRASE = ["dijeron que", "dijo que", "mencionaron que", "mencionan que"]
_RE_ID = re.compile(r"\b([a-z]{2,3})-?(\d{4,6})\b", re.ASCII)
_RE_TIEMPO = re.compile(r"\b(\d{1,2}):(\d{2})(?::(\d{2}))?\b", re.ASCII)
_RE_ANIO = re.compile(r"\b(19\d{2}|20\d{2})\b", re.ASCII)
_RE_TOKEN_ID = re.compile(r"^[a-z]{2,3}\d{4,6}$")


def _vacias(clave: str) -> set[str]:
    return {normalizar(palabra) for palabra in fuente.base()[clave]}


def _semana_de(iso: str) -> dict:
    anio, mes, dia = (int(parte) for parte in iso.split("-"))
    desde_lunes = (dia_semana(anio, mes, dia) + 6) % 7
    lunes = sumar_dias_iso(iso, -desde_lunes)
    return {"desde": lunes, "hasta": sumar_dias_iso(lunes, 6)}


def _extraer_rango(norm: str, referencia: str) -> dict | None:
    if "esta semana" in norm:
        return _semana_de(referencia)
    if "semana pasada" in norm:
        domingo_anterior = sumar_dias_iso(_semana_de(referencia)["desde"], -1)
        return {"desde": sumar_dias_iso(domingo_anterior, -6), "hasta": domingo_anterior}
    if re.search(r"\bhoy\b", norm, re.ASCII):
        return {"desde": referencia, "hasta": referencia}
    if re.search(r"\bayer\b", norm, re.ASCII):
        ayer = sumar_dias_iso(referencia, -1)
        return {"desde": ayer, "hasta": ayer}
    if "este mes" in norm:
        anio, mes, _ = (int(parte) for parte in referencia.split("-"))
        return {"desde": fecha_iso(anio, mes, 1), "hasta": fecha_iso(anio, mes, dias_del_mes(anio, mes))}
    return None


def _extraer_tipo(norm: str) -> str | None:
    for clave, sinonimos in fuente.base()["tipos_material"].items():
        for sinonimo in sinonimos:
            if re.search(rf"\b{re.escape(normalizar(sinonimo))}\b", norm, re.ASCII):
                return clave
    return None


def _entre_comillas(original: str) -> str | None:
    elegido = None
    for patron in (r"«([^»]*)»", r'"([^"]*)"', r"“([^”]*)”"):
        coincidencia = re.search(patron, original)
        if coincidencia and (elegido is None or coincidencia.start() < elegido[0]):
            elegido = (coincidencia.start(), coincidencia.group(1).strip())
    if not elegido or not elegido[1]:
        return None
    return elegido[1]


def _tras_marca(norm: str) -> str | None:
    mejor, marca_elegida = -1, None
    for marca in MARCAS_FRASE:
        indice = norm.find(marca)
        if indice != -1 and (mejor == -1 or indice < mejor):
            mejor, marca_elegida = indice, marca
    if not marca_elegida:
        return None
    resto = norm[mejor + len(marca_elegida):].strip()
    return resto or None


def extraer_datos(texto: str | None) -> dict:
    original = str(texto or "")
    norm = normalizar(original)

    m_id = _RE_ID.search(norm)
    id_material = f"{m_id.group(1)}{m_id.group(2)}".upper() if m_id else None

    tiempo = None
    m_tiempo = _RE_TIEMPO.search(norm)
    if m_tiempo:
        a, b, c = m_tiempo.group(1), m_tiempo.group(2), m_tiempo.group(3)
        tiempo = f"{int(a):02d}:{int(b):02d}:{int(c):02d}" if c is not None else f"00:{int(a):02d}:{int(b):02d}"

    anio = None
    if not id_material:
        m_anio = _RE_ANIO.search(norm)
        anio = m_anio.group(1) if m_anio else None

    vacias_busqueda = _vacias("palabras_vacias_busqueda")
    palabras = [
        token for token in tokenizar(norm)
        if token not in vacias_busqueda and not token.isdigit() and not _RE_TOKEN_ID.match(token)
    ]

    frase = _entre_comillas(original) or _tras_marca(norm)
    vacias_frase = _vacias("palabras_vacias_frase")
    terminos_frase = [raiz(t) for t in tokenizar(normalizar(frase)) if t not in vacias_frase] if frase else []

    return {
        "id": id_material,
        "tiempo": tiempo,
        "tipo": _extraer_tipo(norm),
        "rango": _extraer_rango(norm, fuente.base()["referencia"]["fechaReferencia"]),
        "anio": anio,
        "palabras": palabras,
        "terminos": [raiz(p) for p in palabras],
        "frase": frase,
        "terminosFrase": terminos_frase,
    }
