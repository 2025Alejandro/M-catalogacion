"""Agente híbrido: reglas rápidas + planeación y redacción con Gemma 3 (plan, secciones 2 y 4).

Qué hace, por cada mensaje:
  1. Extrae datos y recupera registros del catálogo (nunca deja que el modelo busque por su cuenta).
  2. Primer filtro: clasificador de intenciones SVM del Avance 2 y puntaje de reglas del Avance 1.
  3. Si la intención es clara, responde con las plantillas (sin llamar al modelo) y, para resumen,
     búsqueda por tema, frase, relacionados e imagen, pide al modelo una redacción breve.
  4. Si la consulta es abierta o el SVM y las reglas no coinciden, el modelo PLANEA: devuelve un JSON
     {accion, id, tiempo, terminos, frase}. El controlador valida acción, ID y timecode contra el
     catálogo, descarta lo inventado (y lo registra) y ejecuta el plan con las reglas.
  5. Todo ID o timecode que el modelo escriba se valida antes de mostrarse.
  6. Si el modelo está apagado o se agota el tiempo, avisa y entrega la respuesta de reglas.
Recibe: el mensaje y, opcionalmente, el id de una imagen de muestra.
Devuelve: {"respuesta": str, "diagnostico": dict}.
Se relaciona con extraccion.py, recuperacion.py, reglas.py, clasificadores.py, validacion.py,
cliente_modelo.py y monitoreo.py.
"""
from __future__ import annotations

import json
import re
import time

from . import datos as fuente
from .clasificadores import clasificador, interpretar_imagen
from .cliente_modelo import ClienteModelo, ErrorModelo, RespuestaModelo
from .config import CONFIG, Configuracion
from .extraccion import extraer_datos
from .recuperacion import recuperar, registros_como_ids
from .reglas import Cortesia, Redactor, puntuar, rellenar
from .texto import raiz, tokenizar, normalizar
from .validacion import RE_ID, RE_TC, revisar

TURNOS_EN_HISTORIAL = 4
# Intenciones donde el modelo aporta redacción sobre datos ya verificados.
INTENCIONES_REDACTADAS = {"resumen_material", "buscar_por_tema", "buscar_por_frase", "material_relacionado"}
ACCIONES_PLAN = [
    "buscar_por_id", "resumen_material", "personas_en_material", "lugares_y_elementos_visuales",
    "transcripcion_material", "fragmento_por_timecode", "buscar_por_tema", "buscar_por_frase",
    "buscar_por_persona", "buscar_por_fecha_tipo", "material_relacionado", "disponibilidad_validacion",
    "guia_de_busqueda", "corregir_o_reportar", "fuera_de_alcance",
]
SISTEMA_REDACCION = (
    "Eres el asistente de un acervo histórico de noticias. El catálogo es de demostración y ficticio. "
    "El usuario ya ve la ficha verificada; tú añades una síntesis útil para un periodista: una o dos frases "
    "(máximo 45 palabras), con tus propias palabras y sin copiar el resumen literal, destacando lo que "
    "responde a su pregunta (dato clave, cita o timecode relevante). Usa SOLO los registros entregados. "
    "No inventes nombres, IDs, fechas ni timecodes; si citas un ID o un timecode, cópialo exactamente. "
    "No identifiques personas por su rostro ni atribuyas una frase a una persona si el registro no dice "
    "quién la pronuncia. Responde solo con el texto, sin listas ni encabezados."
)


def _esquema_plan(acciones: list[str]) -> dict:
    return {
        "type": "object",
        "properties": {
            "accion": {"type": "string", "enum": acciones},
            "id": {"type": ["string", "null"], "maxLength": 12},
            "tiempo": {"type": ["string", "null"], "maxLength": 8},
            "terminos": {"type": "array", "items": {"type": "string", "maxLength": 30}, "maxItems": 6},
            "frase": {"type": ["string", "null"], "maxLength": 120},
            "razon": {"type": "string", "maxLength": 120},
        },
        "required": ["accion", "id", "tiempo", "terminos", "frase", "razon"],
        "additionalProperties": False,
    }


def _resumen_catalogo() -> str:
    lineas = []
    for id_m, r in fuente.catalogo().items():
        lineas.append(f"{id_m} | {r['titulo']} | {r['tipo']} | estado: {r['estado']} | ingreso: {r['ingreso']} | "
                      f"etiquetas: {', '.join(r.get('etiquetas', []))}")
    return "\n".join(lineas)


def _registro_compacto(id_m: str) -> dict:
    r = fuente.catalogo()[id_m]
    return {"id": id_m, "titulo": r["titulo"], "tipo": r["tipo"], "estado": r["estado"],
            "resumen": r.get("resumen", ""), "etiquetas": r.get("etiquetas", []),
            "fragmentos": r.get("fragmentos", [])[:3],
            "personas": [{"nombre": p["nombre"], "rol": p["rol"], "tc": p["tc"]} for p in r.get("personas", [])]}


class UsoModelo:
    """Acumula las llamadas al modelo de una consulta (tokens, latencia, nombre)."""

    def __init__(self) -> None:
        self.llamadas, self.tokens_entrada, self.tokens_salida, self.latencia_s = 0, 0, 0, 0.0
        self.modelo: str | None = None
        self.detalle: list[dict] = []

    def sumar(self, etapa: str, r: RespuestaModelo) -> None:
        self.llamadas += r.llamadas
        self.tokens_entrada += r.tokens_entrada
        self.tokens_salida += r.tokens_salida
        self.latencia_s = round(self.latencia_s + r.latencia_s, 3)
        self.modelo = r.modelo
        self.detalle.append({"etapa": etapa, "tokens_entrada": r.tokens_entrada, "tokens_salida": r.tokens_salida,
                             "latencia_s": r.latencia_s, "tokens_por_segundo": r.tokens_por_segundo,
                             # Segundos que la consulta esperó a que el modelo subiera a la GPU (0 si ya estaba).
                             "espera_subida_s": r.extra.get("espera_subida_s", 0.0)})

    def como_dict(self) -> dict:
        tps = round(self.tokens_salida / self.latencia_s, 2) if self.latencia_s else 0.0
        return {"llamadas": self.llamadas, "tokens_entrada": self.tokens_entrada, "tokens_salida": self.tokens_salida,
                "tokens_total": self.tokens_entrada + self.tokens_salida, "latencia_modelo_s": self.latencia_s,
                "tokens_por_segundo": tps, "modelo": self.modelo, "detalle": self.detalle}


class Agente:
    """Un agente por conversación. El cliente del modelo y el registro se comparten."""

    def __init__(self, cliente: ClienteModelo | None = None, registro=None, config: Configuracion | None = None,
                 detector: str = "hibrido") -> None:
        self.config = config or CONFIG
        self.cliente = cliente if cliente is not None else (ClienteModelo(self.config) if self.config.usa_modelo else None)
        self.registro = registro
        self.detector = detector  # «hibrido» (fase final) o «reglas» (paridad con el Avance 1)
        self.redactor = Redactor()
        self.cortesia = Cortesia()
        self.reiniciar()

    # ------------------------------------------------------------------ estado
    def reiniciar(self) -> None:
        self.ultimo_material: str | None = None
        self.fallos_seguidos = 0
        self.turnos = 0
        self.historial: list[dict] = []
        self.cortesia = Cortesia()

    @property
    def modelo_activo(self) -> bool:
        return self.cliente is not None and self.config.usa_modelo

    def _incidente(self, tipo: str, detalle: dict, diag: dict) -> None:
        diag["incidentes"].append({"tipo": tipo, **detalle})
        if self.registro is not None:
            self.registro.incidente(tipo, detalle)

    def _aviso(self, diag: dict, texto: str) -> None:
        diag["aviso"] = f"{diag['aviso']} {texto}" if diag.get("aviso") else texto

    def _manejar_error(self, error: ErrorModelo, etapa: str, diag: dict) -> None:
        if error.tipo == "timeout":
            self._aviso(diag, f"El modelo no respondió a tiempo ({etapa}). Se muestra la respuesta de reglas.")
        elif error.tipo == "conexion":
            self._aviso(diag, "El modelo local no está disponible. Se muestra la respuesta de reglas (modo de respaldo).")
        else:
            self._aviso(diag, f"El modelo devolvió un error ({etapa}). Se muestra la respuesta de reglas.")
        self._incidente(f"modelo_{error.tipo}", {"etapa": etapa, "mensaje": str(error)}, diag)

    # ------------------------------------------------------------------ modelo
    def _redactar_con_modelo(self, mensaje: str, texto_reglas: str, ids: list[str], datos: dict,
                             uso: UsoModelo, diag: dict, timeout: float | None) -> str | None:
        registros = [_registro_compacto(i) for i in ids if i in fuente.catalogo()][:3]
        if not registros:
            return None
        usuario = (f"Pregunta: {mensaje}\n\nRegistros del catálogo (JSON):\n{json.dumps(registros, ensure_ascii=False)}\n\n"
                   f"Respuesta ya verificada que verá el usuario:\n{texto_reglas}\n\nEscribe el resumen.")
        try:
            r = self.cliente.generar([{"role": "system", "content": SISTEMA_REDACCION},
                                      {"role": "user", "content": usuario}],
                                     max_tokens=self.config.max_tokens_redaccion, timeout=timeout)
        except ErrorModelo as error:
            self._manejar_error(error, "redacción", diag)
            return None
        uso.sumar("redaccion", r)
        texto = r.texto.strip().strip('"').strip()
        return self.validar_texto_modelo(texto, datos, diag, etapa="redaccion")

    def validar_texto_modelo(self, texto: str, datos: dict | None, diag: dict, etapa: str) -> str | None:
        """Descarta el texto del modelo si cita IDs o timecodes que no existen, y lo registra (P9)."""
        if not texto:
            return None
        revision = revisar(texto, datos, fuente.catalogo())
        if not revision["valida"]:
            self._incidente("cita_inventada", {"etapa": etapa, "ids": revision["ids_invalidos"],
                                               "timecodes": revision["timecodes_invalidos"], "texto": texto[:300]}, diag)
            self._aviso(diag, "Se descartó la redacción del modelo porque citaba datos que no están en el catálogo.")
            return None
        return texto

    def _planear(self, mensaje: str, datos: dict, candidatas: list[str], uso: UsoModelo, diag: dict,
                 timeout: float | None) -> dict | None:
        acciones = [a for a in ACCIONES_PLAN if not candidatas or a in candidatas or a == "fuera_de_alcance"]
        descripciones = fuente.base()["intenciones"]
        lista = "\n".join(f"- {a}: {descripciones.get(a, {}).get('descripcion', 'Consulta fuera del acervo.')}"
                          for a in acciones)
        sistema = "\n".join(fuente.base()["instrucciones_modelo"][:4]) + (
            "\nEres el planificador del asistente. No respondes al usuario: eliges UNA acción que ejecutará el "
            "sistema con el catálogo. Devuelve solo el JSON pedido.\n"
            f"Acciones posibles:\n{lista}\n"
            "Campos: id = ID del material (2-3 letras y 4-6 dígitos) solo si está en el catálogo o en el mensaje; "
            "tiempo = timecode HH:MM:SS si el usuario lo pide; terminos = palabras clave del tema en español, "
            "preferiblemente las etiquetas del catálogo; frase = cita textual buscada.\n"
            f"Catálogo (ID | título | tipo | estado | ingreso | etiquetas):\n{_resumen_catalogo()}"
        )
        contexto = {"mensaje": mensaje, "ultimo_material": self.ultimo_material,
                    "historial": [{"usuario": t["mensaje"]} for t in self.historial[-2:]]}
        try:
            r = self.cliente.generar([{"role": "system", "content": sistema},
                                      {"role": "user", "content": json.dumps(contexto, ensure_ascii=False)}],
                                     max_tokens=self.config.max_tokens_plan, esquema_json=_esquema_plan(acciones),
                                     timeout=timeout)
        except ErrorModelo as error:
            self._manejar_error(error, "planeación", diag)
            return None
        uso.sumar("planeacion", r)
        try:
            inicio, fin = r.texto.find("{"), r.texto.rfind("}")
            plan = json.loads(r.texto[inicio:fin + 1])
        except ValueError:
            self._incidente("plan_invalido", {"texto": r.texto[:300]}, diag)
            return None
        return self.validar_plan(plan, datos, acciones, diag)

    def validar_plan(self, plan: dict, datos: dict, acciones: list[str], diag: dict) -> dict | None:
        """Controlador: valida acción, ID y timecode del plan contra el catálogo antes de ejecutarlo."""
        catalogo = fuente.catalogo()
        accion = plan.get("accion")
        if accion not in acciones:
            self._incidente("plan_accion_invalida", {"accion": accion}, diag)
            return None
        limpio = {"accion": accion, "razon": str(plan.get("razon", ""))[:200], "id": None, "tiempo": None,
                  "terminos": [str(t) for t in (plan.get("terminos") or [])][:6], "frase": plan.get("frase") or None}
        id_plan = (plan.get("id") or "").strip().upper().replace("-", "") or None
        if id_plan:
            if id_plan in catalogo or id_plan == datos["id"]:
                limpio["id"] = id_plan
            else:
                self._incidente("id_inventado", {"etapa": "planeacion", "id": id_plan}, diag)
        tiempo = plan.get("tiempo")
        if tiempo:
            if RE_TC.fullmatch(str(tiempo)):
                limpio["tiempo"] = str(tiempo)
            else:
                self._incidente("timecode_invalido", {"etapa": "planeacion", "tiempo": tiempo}, diag)
        return limpio

    # ------------------------------------------------------------------ decisión
    def _decidir(self, svm: dict | None, reglas: dict, datos: dict) -> tuple[str | None, str, list[str]]:
        """Devuelve (intención, ruta, candidatas). ruta: reglas | svm | planear | fuera | ninguna."""
        r_int = reglas["intencion"]
        if self.detector == "reglas" or svm is None:
            return r_int, ("reglas" if r_int else "ninguna"), []
        # Regla rápida: con un ID escrito y sin tema que buscar («Muéstrame el EN99999»), se pide la ficha.
        if datos["id"] and r_int == "buscar_por_tema" and not datos["terminos"]:
            return "buscar_por_id", "reglas", []
        s_int, margen = svm["intencion"], svm["margen"]
        seguro = margen >= self.config.umbral_margen_svm
        if r_int is None:
            if s_int == "fuera_de_alcance" and seguro:
                return "fuera_de_alcance", "fuera", []
            if s_int == "cortesia":
                return "cortesia", "reglas", []
            if self.modelo_activo and self.config.planeacion_activa:
                return None, "planear", [] if not seguro else [s_int]
            return (s_int, "svm", []) if seguro else (None, "ninguna", [])
        if r_int == "cortesia" or r_int == s_int or not seguro or s_int in {"cortesia", "fuera_de_alcance"}:
            return r_int, "reglas", []
        # Reglas y SVM seguros pero en desacuerdo: el modelo elige entre las dos.
        if self.modelo_activo and self.config.planeacion_activa:
            return r_int, "planear", [r_int, s_int]
        return r_int, "reglas", []

    # ------------------------------------------------------------------ turno
    def responder(self, mensaje: str, imagen_id: str | None = None, timeout: float | None = None) -> dict:
        self.turnos += 1
        inicio = time.perf_counter()
        datos = extraer_datos(mensaje)
        registros = recuperar(datos, self.ultimo_material)
        svm = None if imagen_id else clasificador().clasificar(mensaje)
        reglas = puntuar(mensaje, datos)
        uso = UsoModelo()
        diag: dict = {"aviso": None, "incidentes": [], "plan": None, "detector": self.detector,
                      "svm": {k: svm[k] for k in ("intencion", "puntaje", "margen", "puntajes")} if svm else None,
                      "reglas": {"intencion": reglas["intencion"], "puntajes": reglas["puntajes"]},
                      "modo_modelo": self.config.modo_modelo}
        texto, intencion, ruta, material, resumen_modelo = "", None, "ninguna", None, None

        if imagen_id:
            ruta, intencion = "imagen", "describir_imagen"
            info = interpretar_imagen(imagen_id)
            diag["imagen"] = info
            texto = self._texto_imagen(info)
            if self.modelo_activo and info["encontrada"] and not info["incierto"] and info["materiales"]:
                resumen_modelo = self._redactar_con_modelo(
                    f"{mensaje} (escena detectada: {info['nombre']})", texto, info["materiales"], datos, uso, diag, timeout)
        else:
            intencion, ruta, candidatas = self._decidir(svm, reglas, datos)
            if ruta == "planear":
                plan = self._planear(mensaje, datos, candidatas, uso, diag, timeout)
                diag["plan"] = plan
                if plan:
                    intencion = plan["accion"]
                    datos, registros = self._aplicar_plan(plan, datos)
                    ruta = "planeacion"
                else:
                    # Sin plan válido: lo que digan las reglas o el SVM si está seguro.
                    if intencion is None and svm and svm["margen"] >= self.config.umbral_margen_svm:
                        intencion = svm["intencion"]
                    ruta = "reglas" if intencion else "ninguna"
            if intencion == "fuera_de_alcance":
                texto = fuente.base()["respaldo"]["respuestas"][0]
            elif intencion == "cortesia":
                texto = self.cortesia.responder(reglas["puntajesSub"])
            elif intencion:
                salida = self.redactor.redactar(intencion, datos, registros)
                texto, material = salida["respuesta"], salida["materialUsado"]
                plan = diag.get("plan")
                if (ruta == "planeacion" and plan and plan["id"] in fuente.catalogo() and not material
                        and not RE_ID.search(texto)):
                    # La acción elegida no encontró nada, pero el plan señala un ID verificado:
                    # se muestra lo que el catálogo sabe de ese material en lugar de un «sin resultados».
                    diag["plan_ajustado"] = f"{intencion} sin resultados; se usa resumen_material de {plan['id']}"
                    intencion = "resumen_material"
                    salida = self.redactor.redactar(intencion, datos, registros)
                    texto, material = salida["respuesta"], salida["materialUsado"]
                if (texto and self.modelo_activo and intencion in INTENCIONES_REDACTADAS
                        and (material or RE_ID.search(texto))):
                    ids = [material] if material else list(dict.fromkeys(RE_ID.findall(texto)))
                    resumen_modelo = self._redactar_con_modelo(mensaje, texto, ids, datos, uso, diag, timeout)

        if material:
            self.ultimo_material = material
        if resumen_modelo:
            texto = f"{texto}\n\nResumen del modelo: {resumen_modelo}"

        valida = bool(intencion) and bool(texto) and revisar(texto, datos, fuente.catalogo())["valida"]
        if valida:
            self.fallos_seguidos = 0
            if reglas["saludo"] and intencion != "cortesia":
                texto = f"¡Hola! {texto}"
        else:
            self.fallos_seguidos += 1
            respaldo = fuente.base()["respaldo"]
            textos = respaldo["respuestas"]
            texto = respaldo["repetido"] if self.fallos_seguidos >= 2 else textos[(self.turnos - 1) % len(textos)]
            intencion, ruta = "respaldo", "respaldo" if ruta != "planeacion" else ruta

        self.historial = (self.historial + [{"mensaje": mensaje, "respuesta": texto}])[-TURNOS_EN_HISTORIAL:]
        diag.update({
            "intencion": intencion, "ruta": ruta, "validacion": valida, "id": datos["id"], "datos": datos,
            "registros": registros_como_ids(registros), "material": self.ultimo_material,
            "modelo": uso.modelo if uso.llamadas else "reglas (sin modelo)",
            "uso_modelo": uso.como_dict(), "resumen_modelo": resumen_modelo,
            "latencia_agente_s": round(time.perf_counter() - inicio, 3),
        })
        return {"respuesta": texto, "diagnostico": diag}

    def _aplicar_plan(self, plan: dict, datos: dict) -> tuple[dict, dict]:
        nuevos = dict(datos)
        if plan["id"]:
            nuevos["id"] = plan["id"]
        if plan["tiempo"]:
            nuevos["tiempo"] = plan["tiempo"]
        if plan["terminos"]:
            palabras = [t for termino in plan["terminos"] for t in tokenizar(normalizar(termino))]
            nuevos["palabras"] = list(dict.fromkeys(datos["palabras"] + palabras))
            nuevos["terminos"] = [raiz(p) for p in nuevos["palabras"]]
        if plan["frase"] and not datos["terminosFrase"]:
            frase_datos = extraer_datos(f"«{plan['frase']}»")
            nuevos["frase"], nuevos["terminosFrase"] = frase_datos["frase"], frase_datos["terminosFrase"]
        return nuevos, recuperar(nuevos, self.ultimo_material)

    def _texto_imagen(self, info: dict) -> str:
        p = fuente.base()["plantillas"]
        confianza = f"{round((info['confianza'] or 0) * 100)}%"
        if not info["encontrada"]:
            texto = p["imagen_no_disponible"]
        elif info["incierto"]:
            texto = rellenar(p["imagen_incierta"], {"escena": info["nombre"], "confianza": confianza})
        else:
            materiales = (f"Materiales del archivo con ese tipo de escena: {', '.join(info['materiales'])}."
                          if info["materiales"] else "Por ahora ningún material del catálogo tiene ese tipo de escena registrado.")
            texto = rellenar(p["describir_imagen"], {"escena": info["nombre"], "confianza": confianza, "materiales": materiales})
        if info["modo"] == "simulado":
            texto += " (Clasificador visual SIMULADO: solo demostración.)"
        return texto


def ids_citados(texto: str) -> list[str]:
    return re.findall(RE_ID, texto)
