"""Motor de reglas: la «respuesta de reglas» rápida y barata (traducción de src/chatbot/modeloSimulado.js).

Qué hace: puntúa intenciones con las frases del JSON y redacta la respuesta rellenando plantillas
con datos del catálogo. No usa IA ni red. Es lo que contesta cuando la confianza es alta, cuando el
modelo está apagado o tarda demasiado, y lo que ejecuta el plan JSON que proponga el modelo.
Recibe: mensaje, datos extraídos, registros recuperados e intención.
Devuelve: intención, respuesta, puntajes, saludo y material usado.
Se relaciona con texto.py, datos.py y agente.py.
"""
from __future__ import annotations

import re
from functools import lru_cache

from . import datos as fuente
from .texto import distancia_edicion, raices, tc_a_segundos

PESO_FUERTE, PESO_CLAVE, UMBRAL_INTENCION, BONO_ID, BONO_TIMECODE = 3, 1, 2, 2, 4

INTENCIONES_DE_MATERIAL = {
    "buscar_por_id", "resumen_material", "personas_en_material", "lugares_y_elementos_visuales",
    "transcripcion_material", "fragmento_por_timecode", "material_relacionado", "disponibilidad_validacion",
}
_RE_CAMPO = re.compile(r"\{([a-zA-Z0-9_]+)\}")


def rellenar(plantilla: str, campos: dict) -> str:
    return _RE_CAMPO.sub(lambda m: "" if campos.get(m.group(1)) is None else str(campos[m.group(1)]), plantilla)


def etiqueta_estado(clave: str) -> str:
    estados = fuente.base()["estados"]
    return estados[clave]["etiqueta"] if clave in estados else clave


def esta_procesado(registro: dict) -> bool:
    return registro["estado"] in {"completado", "pendiente_revision"}


def _compilar(definicion: dict) -> list[tuple[list[str], int]]:
    mapa: dict[tuple, int] = {}
    for frases, peso_unitario in ((definicion.get("claves"), PESO_CLAVE), (definicion.get("fuertes"), PESO_FUERTE)):
        for frase in frases or []:
            lista = tuple(raices(frase))
            if lista:
                mapa[lista] = max(mapa.get(lista, 0), peso_unitario * len(lista))
    return [(list(r), p) for r, p in mapa.items()]


@lru_cache(maxsize=1)
def _reglas_compiladas() -> tuple[dict, dict]:
    intenciones = fuente.base()["intenciones"]
    sustantivas = {n: _compilar(d) for n, d in intenciones.items() if n != "cortesia"}
    sub = {n: _compilar(d) for n, d in intenciones["cortesia"]["subintenciones"].items()}
    return sustantivas, sub


def _frase_coincide(raices_frase: list[str], tokens: list[str]) -> bool:
    if len(raices_frase) == 1:
        buscada = raices_frase[0]
        return any(t == buscada or (len(t) >= 6 and len(buscada) >= 6 and distancia_edicion(t, buscada) <= 1)
                   for t in tokens)
    n = len(raices_frase)
    return any(tokens[i:i + n] == raices_frase for i in range(len(tokens) - n + 1))


def _sumar(reglas, tokens) -> int:
    return sum(peso for r, peso in reglas if _frase_coincide(r, tokens))


def puntuar(mensaje: str, datos: dict) -> dict:
    """Puntaje por reglas. En empate gana la intención que aparece antes en el JSON."""
    tokens = raices(mensaje)
    sustantivas, sub = _reglas_compiladas()
    lista = []
    for nombre, reglas in sustantivas.items():
        puntaje = _sumar(reglas, tokens)
        if nombre == "buscar_por_id" and datos["id"]:
            puntaje += BONO_ID
        if nombre == "fragmento_por_timecode" and datos["tiempo"]:
            puntaje += BONO_TIMECODE
        lista.append({"intencion": nombre, "puntaje": puntaje})
    puntajes_sub = {nombre: _sumar(reglas, tokens) for nombre, reglas in sub.items()}
    lista.append({"intencion": "cortesia", "puntaje": max([0, *puntajes_sub.values()])})

    candidatas = [x for x in lista if x["intencion"] != "cortesia" and x["puntaje"] >= UMBRAL_INTENCION]
    intencion = None
    if candidatas:
        intencion = sorted(candidatas, key=lambda x: -x["puntaje"])[0]["intencion"]
    elif any(p > 0 for p in puntajes_sub.values()):
        intencion = "cortesia"
    return {
        "intencion": intencion,
        "puntajes": sorted(lista, key=lambda x: -x["puntaje"])[:3],
        "saludo": puntajes_sub.get("saludo", 0) > 0,
        "puntajesSub": puntajes_sub,
    }


def _fragmento_mas_cercano(fragmentos: list[dict], tiempo: str) -> dict:
    objetivo = tc_a_segundos(tiempo)
    return min(fragmentos, key=lambda f: (abs(tc_a_segundos(f["tc"]) - objetivo), f["tc"]))


def _descripcion_filtro(datos: dict) -> str:
    texto = ""
    if datos["tipo"]:
        texto += f" de tipo «{datos['tipo']}»"
    if datos["rango"]:
        texto += f" ingresados del {datos['rango']['desde']} al {datos['rango']['hasta']}"
    if datos["anio"]:
        texto += f" del año {datos['anio']}"
    return texto


class Redactor:
    """Rellena plantillas. Cada método recibe solo datos del catálogo ya recuperados."""

    def __init__(self) -> None:
        self.p = fuente.base()["plantillas"]
        self.catalogo = fuente.catalogo()

    def ficha(self, id_m, r):
        return rellenar(self.p["ficha"], {"id": id_m, "titulo": r["titulo"], "tipo": r["tipo"],
                                          "duracion": r["duracion"], "ingreso": r["ingreso"],
                                          "estado": etiqueta_estado(r["estado"])})

    def resumen(self, id_m, r):
        if not r.get("resumen"):
            return rellenar(self.p["resumen_sin_datos"], {"id": id_m, "estado": etiqueta_estado(r["estado"])})
        return rellenar(self.p["resumen"], {"id": id_m, "titulo": r["titulo"], "resumen": r["resumen"],
                                            "etiquetas": ", ".join(r.get("etiquetas", []))})

    def personas(self, id_m, r):
        if not esta_procesado(r):
            return rellenar(self.p["personas_sin_procesar"], {"id": id_m, "estado": etiqueta_estado(r["estado"])})
        if r.get("personas"):
            lineas = "\n".join(rellenar(self.p["personas_linea"], per) for per in r["personas"])
            return rellenar(self.p["personas_con_datos"], {"id": id_m, "lineas": lineas})
        return rellenar(self.p["personas_ninguna"], {"id": id_m,
                                                     "descripcion_personas": r.get("descripcion_personas", "")}).rstrip()

    def lugares(self, id_m, r):
        if not esta_procesado(r):
            return rellenar(self.p["lugares_sin_procesar"], {"id": id_m, "estado": etiqueta_estado(r["estado"])})
        return rellenar(self.p["lugares_con_datos"], {"id": id_m, "lugares": ", ".join(r.get("lugares", [])),
                                                      "elementos": "; ".join(r.get("elementos_visuales", []))})

    def transcripcion(self, id_m, r):
        if not r.get("fragmentos"):
            return rellenar(self.p["transcripcion_sin_datos"], {"id": id_m, "estado": etiqueta_estado(r["estado"])})
        lineas = "\n".join(rellenar(self.p["fragmento_linea"], f) for f in r["fragmentos"])
        return rellenar(self.p["transcripcion_con_datos"], {"id": id_m, "lineas": lineas})

    def timecode(self, id_m, r, datos):
        if not r.get("fragmentos"):
            return rellenar(self.p["transcripcion_sin_datos"], {"id": id_m, "estado": etiqueta_estado(r["estado"])})
        if not datos["tiempo"]:
            return self.transcripcion(id_m, r)
        f = _fragmento_mas_cercano(r["fragmentos"], datos["tiempo"])
        return rellenar(self.p["timecode_con_datos"], {"id": id_m, "tiempo": datos["tiempo"], "tc": f["tc"], "texto": f["texto"]})

    def relacionados(self, id_m, registros):
        lista = registros["relacionados"][:3]
        if not lista:
            return rellenar(self.p["relacionados_sin_datos"], {"id": id_m})
        lineas = "\n".join(rellenar(self.p["relacionado_linea"], {
            "id": x["id"], "titulo": self.catalogo[x["id"]]["titulo"], "comun": ", ".join(x["enComun"])}) for x in lista)
        return rellenar(self.p["relacionados_con_datos"], {"id": id_m, "lineas": lineas})

    def disponibilidad(self, id_m, r):
        campos = {"id": id_m, "estado": etiqueta_estado(r["estado"])}
        if r["estado"] == "completado":
            return rellenar(self.p["disp_completado"], campos)
        if r["estado"] == "pendiente_revision":
            return rellenar(self.p["disp_pendiente_revision"], campos)
        if r["estado"] == "error":
            return rellenar(self.p["disp_error"], {**campos, "detalle": r.get("detalle_error") or "causa no especificada"})
        return rellenar(self.p["disp_en_proceso"], campos)

    def corregir(self, id_m, r):
        campos = {"id": id_m, "estado": etiqueta_estado(r["estado"])}
        if r["estado"] == "pendiente_revision":
            return rellenar(self.p["corregir_pendiente_revision"], campos)
        if r["estado"] == "completado":
            return rellenar(self.p["corregir_aprobado"], campos)
        return rellenar(self.p["corregir_otro_estado"], campos)

    def tema(self, datos, registros):
        if not datos["terminos"]:
            return self.p["tema_sin_terminos"]
        if not registros["porTerminos"]:
            return rellenar(self.p["tema_sin_resultados"], {"terminos": " ".join(datos["palabras"])})
        lineas = [rellenar(self.p["resultados_encabezado"], {"n": min(len(registros["porTerminos"]), 3)})]
        for item in registros["porTerminos"][:3]:
            r = self.catalogo[item["id"]]
            lineas.append(rellenar(self.p["resultado_linea"], {"id": item["id"], "titulo": r["titulo"],
                                                               "estado": etiqueta_estado(r["estado"])}))
            if item["mejorFragmento"]:
                lineas.append(rellenar(self.p["resultado_fragmento"], item["mejorFragmento"]))
            elif not r.get("fragmentos"):
                lineas.append(self.p["resultado_sin_transcripcion"])
        return "\n".join(lineas)

    def frase(self, datos, registros):
        if not datos["terminosFrase"]:
            return self.p["frase_sin_datos"]
        if not registros["porFrase"]:
            return self.p["frase_sin_resultados"]
        lineas = "\n".join(rellenar(self.p["frase_linea"], {
            "id": x["id"], "titulo": self.catalogo[x["id"]]["titulo"], "tc": x["fragmento"]["tc"],
            "texto": x["fragmento"]["texto"]}) for x in registros["porFrase"][:3])
        return rellenar(self.p["frase_con_resultados"], {"lineas": lineas})

    def persona(self, datos):
        terminos = datos["terminos"]
        if not terminos:
            return self.p["persona_sin_datos"]
        apariciones = []
        for id_m, r in self.catalogo.items():
            for per in r.get("personas", []):
                bolsa = set(raices(f"{per['nombre']} {per['rol']}"))
                if all(t in bolsa for t in terminos):
                    apariciones.append({"id": id_m, "titulo": r["titulo"], "nombre": per["nombre"],
                                        "tc": per["tc"], "origen": per["origen"]})
        if not apariciones:
            return rellenar(self.p["persona_sin_resultados"], {"terminos": " ".join(datos["palabras"])})
        lineas = "\n".join(rellenar(self.p["persona_linea"], x) for x in apariciones[:3])
        return rellenar(self.p["persona_con_resultados"], {"nombre": apariciones[0]["nombre"], "lineas": lineas})

    def filtro(self, datos, registros):
        if not (datos["tipo"] or datos["rango"] or datos["anio"]):
            return self.p["filtro_sin_datos"]
        descripcion = _descripcion_filtro(datos)
        if not registros["porFiltro"]:
            return rellenar(self.p["filtro_sin_resultados"], {"descripcion_filtro": descripcion})
        lineas = [rellenar(self.p["filtro_encabezado"], {"n": min(len(registros["porFiltro"]), 5),
                                                         "descripcion_filtro": descripcion})]
        for id_m in registros["porFiltro"][:5]:
            r = self.catalogo[id_m]
            lineas.append(rellenar(self.p["filtro_linea"], {"id": id_m, "titulo": r["titulo"],
                                                            "estado": etiqueta_estado(r["estado"]), "ingreso": r["ingreso"]}))
        return "\n".join(lineas)

    def redactar(self, intencion: str, datos: dict, registros: dict) -> dict:
        """Elige la plantilla de la intención y, si hace falta un material, lo resuelve."""
        if intencion == "describir_imagen":
            return {"respuesta": self.p["imagen_sin_adjunto"], "materialUsado": None}
        if intencion == "guia_de_busqueda":
            return {"respuesta": self.p["guia"], "materialUsado": None}
        if intencion == "corregir_o_reportar" and not datos["id"] and not registros["porContexto"]:
            return {"respuesta": self.p["corregir_sin_id"], "materialUsado": None}
        if intencion == "buscar_por_tema":
            return {"respuesta": self.tema(datos, registros), "materialUsado": None}
        if intencion == "buscar_por_frase":
            return {"respuesta": self.frase(datos, registros), "materialUsado": None}
        if intencion == "buscar_por_persona":
            return {"respuesta": self.persona(datos), "materialUsado": None}
        if intencion == "buscar_por_fecha_tipo":
            return {"respuesta": self.filtro(datos, registros), "materialUsado": None}
        if intencion not in INTENCIONES_DE_MATERIAL and intencion != "corregir_o_reportar":
            return {"respuesta": "", "materialUsado": None}
        if datos["id"] and not registros["porId"]:
            return {"respuesta": rellenar(self.p["id_inexistente"], {"id": datos["id"]}), "materialUsado": None}
        id_m = registros["porId"] or registros["porContexto"]
        if not id_m or id_m not in self.catalogo:
            return {"respuesta": self.p["pedir_id"], "materialUsado": None}
        r = self.catalogo[id_m]
        texto = {
            "buscar_por_id": lambda: self.ficha(id_m, r),
            "resumen_material": lambda: self.resumen(id_m, r),
            "personas_en_material": lambda: self.personas(id_m, r),
            "lugares_y_elementos_visuales": lambda: self.lugares(id_m, r),
            "transcripcion_material": lambda: self.transcripcion(id_m, r),
            "fragmento_por_timecode": lambda: self.timecode(id_m, r, datos),
            "material_relacionado": lambda: self.relacionados(id_m, registros),
            "disponibilidad_validacion": lambda: self.disponibilidad(id_m, r),
            "corregir_o_reportar": lambda: self.corregir(id_m, r),
        }[intencion]()
        return {"respuesta": texto, "materialUsado": id_m}


class Cortesia:
    """Rota las respuestas de saludo, despedida y agradecimiento."""

    def __init__(self) -> None:
        self.contadores: dict[str, int] = {}

    def responder(self, puntajes_sub: dict) -> str:
        sub = fuente.base()["intenciones"]["cortesia"]["subintenciones"]
        ganadora = max(sub, key=lambda n: (puntajes_sub.get(n, 0), -list(sub).index(n)))
        usados = self.contadores.get(ganadora, 0)
        self.contadores[ganadora] = usados + 1
        respuestas = sub[ganadora]["respuestas"]
        return respuestas[usados % len(respuestas)]
