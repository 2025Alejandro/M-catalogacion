"""Índice del acervo y recuperación de registros (traducción de src/chatbot/recuperacion.js).

Qué hace: prepara una vez las raíces del catálogo y devuelve, por consulta, los registros que
encajan por ID, contexto, términos, frase, filtro y etiquetas compartidas.
Recibe: los datos extraídos y el último material de la conversación.
Devuelve: grupos de coincidencias ya ordenados (mismas claves que en JavaScript).
Se relaciona con texto.py, datos.py, reglas.py y agente.py. El modelo nunca busca por su cuenta.
"""
from __future__ import annotations

import math
import re
from functools import lru_cache

from . import datos as fuente
from .texto import normalizar, raices


@lru_cache(maxsize=1)
def _indice() -> list[dict]:
    entradas = []
    for id_material, registro in fuente.catalogo().items():
        meta = " ".join([registro["titulo"], registro.get("resumen", ""), registro["tipo"],
                         *registro.get("etiquetas", []), *registro.get("palabras_relacionadas", [])])
        entradas.append({
            "id": id_material,
            "registro": registro,
            "meta": set(raices(meta)),
            "fragmentos": [{"tc": f["tc"], "texto": f["texto"], "raices": set(raices(f["texto"]))}
                           for f in registro.get("fragmentos", [])],
        })
    return entradas


def _compartidos(terminos, bolsa) -> int:
    return sum(1 for termino in terminos if termino in bolsa)


def _por_terminos(terminos: list[str]) -> list[dict]:
    distintos = list(dict.fromkeys(terminos))
    if not distintos:
        return []
    resultados = []
    for entrada in _indice():
        coinciden = [t for t in distintos
                     if t in entrada["meta"] or any(t in f["raices"] for f in entrada["fragmentos"])]
        if not coinciden:
            continue
        mejor, mejor_cuenta = None, 0
        for fragmento in entrada["fragmentos"]:
            cuenta = _compartidos(distintos, fragmento["raices"])
            if cuenta > mejor_cuenta:
                mejor_cuenta, mejor = cuenta, {"tc": fragmento["tc"], "texto": fragmento["texto"]}
        resultados.append({"cantidad": len(coinciden), "id": entrada["id"], "mejorFragmento": mejor})
    resultados.sort(key=lambda r: (-r["cantidad"], r["id"]))
    return resultados


def _por_frase(terminos_frase: list[str]) -> list[dict]:
    if not terminos_frase:
        return []
    n = len(terminos_frase)
    necesarios = max(min(2, n), math.ceil(0.6 * n))
    resultados = []
    for entrada in _indice():
        mejor, mejor_k = None, 0
        for fragmento in entrada["fragmentos"]:
            k = _compartidos(terminos_frase, fragmento["raices"])
            if k > mejor_k:
                mejor_k, mejor = k, fragmento
        if mejor and mejor_k >= necesarios:
            resultados.append({"k": mejor_k, "id": entrada["id"],
                               "fragmento": {"tc": mejor["tc"], "texto": mejor["texto"]}})
    resultados.sort(key=lambda r: (-r["k"], r["id"]))
    return resultados


def _por_filtro(datos: dict) -> list[str]:
    if not (datos["tipo"] or datos["rango"] or datos["anio"]):
        return []
    elegidos = []
    for entrada in _indice():
        registro = entrada["registro"]
        if datos["tipo"] and normalizar(registro["tipo"]) != normalizar(datos["tipo"]):
            continue
        if datos["rango"] and not (datos["rango"]["desde"] <= registro["ingreso"] <= datos["rango"]["hasta"]):
            continue
        if datos["anio"]:
            en_texto = re.search(rf"\b{datos['anio']}\b",
                                 normalizar(f"{registro['titulo']} {registro.get('resumen', '')}"))
            if registro["ingreso"][:4] != datos["anio"] and not en_texto:
                continue
        elegidos.append(entrada)
    # Ingreso descendente y, en empate, ID descendente.
    elegidos.sort(key=lambda e: (e["registro"]["ingreso"], e["id"]), reverse=True)
    return [e["id"] for e in elegidos]


def _relacionados(base_id: str | None) -> list[dict]:
    catalogo = fuente.catalogo()
    if not base_id or base_id not in catalogo:
        return []
    raices_base = set(raices(" ".join(catalogo[base_id].get("etiquetas", []))))
    if not raices_base:
        return []
    resultados = []
    for entrada in _indice():
        if entrada["id"] == base_id:
            continue
        en_comun = [e for e in entrada["registro"].get("etiquetas", [])
                    if any(r in raices_base for r in raices(e))]
        if en_comun:
            resultados.append({"cantidad": len(en_comun), "id": entrada["id"], "enComun": en_comun})
    resultados.sort(key=lambda r: (-r["cantidad"], r["id"]))
    return resultados


def recuperar(datos: dict, ultimo_material: str | None) -> dict:
    catalogo = fuente.catalogo()
    por_id = datos["id"] if datos["id"] and datos["id"] in catalogo else None
    por_contexto = ultimo_material or None
    return {
        "porId": por_id,
        "porContexto": por_contexto,
        "porTerminos": _por_terminos(datos["terminos"]),
        "porFrase": _por_frase(datos["terminosFrase"]),
        "porFiltro": _por_filtro(datos),
        "relacionados": _relacionados(por_id or por_contexto),
    }


def registros_como_ids(registros: dict) -> dict:
    """Versión compacta para el diagnóstico: solo los IDs de cada criterio."""
    return {
        "porId": registros["porId"],
        "porContexto": registros["porContexto"],
        "porTerminos": [r["id"] for r in registros["porTerminos"]],
        "porFrase": [r["id"] for r in registros["porFrase"]],
        "porFiltro": list(registros["porFiltro"]),
        "relacionados": [r["id"] for r in registros["relacionados"]],
    }
