"""Validación de lo que se va a mostrar (traducción de src/chatbot/validacion.js, ampliada).

Qué hace: comprueba que cada ID y cada timecode citado existan en el catálogo o los haya escrito
el usuario. Además devuelve cuáles sobran, para registrar el incidente cuando el modelo los inventa.
Recibe: el texto, los datos extraídos y el catálogo.
Devuelve: un diccionario {valida, ids_invalidos, timecodes_invalidos}.
Se relaciona con agente.py: si el texto del modelo no pasa, se descarta y se registra.
"""
from __future__ import annotations

import re

RE_ID = re.compile(r"\b[A-Z]{2,3}\d{4,6}\b")
RE_TC = re.compile(r"\b\d{2}:\d{2}:\d{2}\b")


def timecodes_permitidos(catalogo: dict, datos: dict | None) -> set[str]:
    permitidos = set()
    if datos and datos.get("tiempo"):
        permitidos.add(datos["tiempo"])
    for registro in catalogo.values():
        if registro.get("duracion"):
            permitidos.add(registro["duracion"])
        permitidos.update(f["tc"] for f in registro.get("fragmentos", []))
        permitidos.update(p["tc"] for p in registro.get("personas", []) if p.get("tc"))
    return permitidos


def revisar(texto: str, datos: dict | None, catalogo: dict) -> dict:
    id_usuario = (datos or {}).get("id")
    ids_invalidos = sorted({i for i in RE_ID.findall(texto) if i not in catalogo and i != id_usuario})
    permitidos = timecodes_permitidos(catalogo, datos)
    tcs_invalidos = sorted({t for t in RE_TC.findall(texto) if t not in permitidos})
    return {"valida": not ids_invalidos and not tcs_invalidos,
            "ids_invalidos": ids_invalidos, "timecodes_invalidos": tcs_invalidos}


def validar_respuesta(texto: str, datos: dict | None, catalogo: dict) -> bool:
    return revisar(texto, datos, catalogo)["valida"]
