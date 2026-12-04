"""Clasificador de intenciones (SVM del Avance 2) y clasificador visual (ResNet50 del Avance 2).

Qué hace:
  - ClasificadorIntenciones aplica el TF-IDF + LinearSVC exportado en modeloIntenciones.json con el
    mismo preprocesamiento de ml/preprocesamiento.py (NLTK Snowball). Es el primer filtro del agente.
  - interpretar_imagen lee la predicción guardada de una imagen de muestra (prediccionesVisual.json)
    y busca materiales del catálogo con esa escena. No ejecuta la red ni identifica personas.
Recibe: texto del usuario o id de muestra.
Devuelve: intención, puntaje, margen y tres mayores; o clase, confianza, modo y materiales.
Se relaciona con agente.py. Ningún componente cambia respecto al Avance 2 (plan, sección 1).
"""
from __future__ import annotations

import math
import re
import unicodedata
from functools import lru_cache

from nltk.stem.snowball import SpanishStemmer

from . import datos as fuente
from .config import CONFIG

_STEMMER = SpanishStemmer()
_RE_ID = re.compile(r"\b[a-zA-Z]{2}\d{5}\b")
_RE_TIEMPO = re.compile(r"\b\d{1,2}:\d{2}(?::\d{2})?\b")
_RE_TOKEN = re.compile(r"[a-z0-9]+")
_MARCADORES = {"idmaterial", "timecode"}


def _normalizar_para_modelo(texto: str) -> str:
    texto = _RE_TIEMPO.sub(" timecode ", _RE_ID.sub(" idmaterial ", str(texto or "")))
    return "".join(c for c in unicodedata.normalize("NFD", texto.lower()) if unicodedata.category(c) != "Mn")


class ClasificadorIntenciones:
    def __init__(self, modelo: dict | None = None) -> None:
        self.modelo = modelo or fuente.modelo_intenciones()
        self.stop = set(self.modelo["stopwords"])
        self.vocabulario = self.modelo["vocabulario"]

    def preprocesar(self, texto: str) -> list[str]:
        tokens = [t for t in _RE_TOKEN.findall(_normalizar_para_modelo(texto)) if t not in self.stop]
        return [t if t in _MARCADORES else _STEMMER.stem(t) for t in tokens]

    def clasificar(self, texto: str) -> dict:
        tokens = self.preprocesar(texto)
        gramas = tokens + [f"{a} {b}" for a, b in zip(tokens, tokens[1:])]
        conteo: dict[int, int] = {}
        for g in gramas:
            i = self.vocabulario.get(g)
            if i is not None:
                conteo[i] = conteo.get(i, 0) + 1
        x = {i: (1 + math.log(c)) * self.modelo["idf"][i] for i, c in conteo.items()}
        norma = math.sqrt(sum(v * v for v in x.values())) or 1.0
        puntajes = [
            {"clase": clase, "puntaje": self.modelo["intercepto"][k] + sum(self.modelo["coef"][k][i] * v / norma for i, v in x.items())}
            for k, clase in enumerate(self.modelo["clases"])
        ]
        orden = sorted(puntajes, key=lambda p: -p["puntaje"])
        return {
            "intencion": orden[0]["clase"],
            "puntaje": round(orden[0]["puntaje"], 4),
            "margen": round(orden[0]["puntaje"] - orden[1]["puntaje"], 4),
            "puntajes": [{"clase": p["clase"], "puntaje": round(p["puntaje"], 4)} for p in orden[:3]],
            "tokens": tokens,
        }


@lru_cache(maxsize=1)
def clasificador() -> ClasificadorIntenciones:
    return ClasificadorIntenciones()


def muestras_visuales() -> list[dict]:
    return fuente.predicciones_visual().get("muestras", [])


def interpretar_imagen(muestra_id: str) -> dict:
    predicciones = fuente.predicciones_visual()
    modo = predicciones.get("modo", "simulado")
    muestra = next((m for m in predicciones.get("muestras", []) if m["id"] == muestra_id), None)
    if not muestra:
        return {"clase": None, "nombre": "", "confianza": 0.0, "modo": modo, "incierto": True,
                "materiales": [], "encontrada": False}
    clase, confianza = muestra["clase_predicha"], muestra["confianza"]
    incierto = confianza < CONFIG.umbral_visual
    materiales = [] if incierto else sorted(
        id_m for id_m, r in fuente.catalogo().items() if clase in r.get("escenas", []))
    return {"clase": clase, "nombre": fuente.base()["escenas_visuales"].get(clase, clase),
            "confianza": confianza, "modo": modo, "incierto": incierto, "materiales": materiales,
            "encontrada": True}
