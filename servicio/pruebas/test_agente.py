"""Pruebas del agente híbrido sin GPU (cliente del modelo falso).

Qué hace: cubre las 10 preguntas de referencia en modo simulado y con modelo, y los escenarios
P1-P9 de la sección 7 que no dependen del hardware: redacción, planeación, ID inventado,
modelo apagado, tiempo agotado y fuera de alcance sin llamar al modelo.
Se relaciona con catalogacion/agente.py y conftest.py.
"""
from __future__ import annotations

import pytest

from catalogacion.agente import Agente
from catalogacion.monitoreo import MuestreadorGPU, RegistroConsultas
from catalogacion.validacion import RE_ID
from catalogacion import datos as fuente
from conftest import CARPETA, ClienteFalso, cargar_json, configuracion, contiene

REFERENCIA = cargar_json(CARPETA / "preguntas_referencia.json")


def agente_simulado():
    return Agente(cliente=None, config=configuracion(modo_modelo="simulado"))


def agente_con(cliente, tmp_path=None, **cambios):
    registro = RegistroConsultas(MuestreadorGPU(), tmp_path) if tmp_path else None
    return Agente(cliente=cliente, registro=registro, config=configuracion(modo_modelo="vllm", **cambios))


def comprobar_referencia(salida, caso):
    assert salida["diagnostico"]["intencion"] == caso["intencion"], salida["diagnostico"]
    for fragmento in caso["debe_contener"]:
        assert contiene(salida["respuesta"], fragmento), (fragmento, salida["respuesta"])
    citados = set(RE_ID.findall(salida["respuesta"]))
    assert citados <= set(fuente.catalogo()) | {"EN99999"}
    assert set(caso["ids_esperados"]) <= citados


@pytest.mark.parametrize("caso", REFERENCIA, ids=lambda c: f"ref{c['n']}")
def test_referencia_modo_simulado(caso):
    comprobar_referencia(agente_simulado().responder(caso["pregunta"]), caso)


@pytest.mark.parametrize("caso", REFERENCIA, ids=lambda c: f"ref{c['n']}")
def test_referencia_con_modelo(caso):
    # El modelo falso contesta un plan coherente si se lo piden; si no, una redacción neutra.
    plan = {"accion": caso["intencion"], "id": (caso["ids_esperados"] or [None])[0], "tiempo": None,
            "terminos": [], "frase": None, "razon": "prueba"}
    cliente = ClienteFalso(por_defecto="Resumen breve de los registros entregados.")
    cliente.generar_original = cliente.generar

    def generar(mensajes, max_tokens, esquema_json=None, timeout=None):
        if esquema_json is not None:
            cliente.respuestas.insert(0, plan)
        return cliente.generar_original(mensajes, max_tokens, esquema_json, timeout)

    cliente.generar = generar
    comprobar_referencia(agente_con(cliente).responder(caso["pregunta"]), caso)


def test_p1_resumen_incluye_redaccion_del_modelo():
    cliente = ClienteFalso(["Una funcionaria presenta la ampliación del metro en NT20045 y anuncia que no subirá la tarifa."])
    salida = agente_con(cliente).responder("¿De qué trata el material NT20045?")
    assert "Resumen del modelo:" in salida["respuesta"]
    assert salida["diagnostico"]["uso_modelo"]["tokens_entrada"] == 120
    assert len(cliente.llamadas) == 1


def test_p2_id_inexistente_no_inventa():
    cliente = ClienteFalso()
    salida = agente_con(cliente).responder("Muéstrame el EN99999")
    assert contiene(salida["respuesta"], "no existe en el catálogo")
    assert cliente.llamadas == []


def test_p6_fuera_de_alcance_sin_llamar_al_modelo():
    cliente = ClienteFalso()
    salida = agente_con(cliente).responder("¿Qué clima hará mañana?")
    assert salida["diagnostico"]["intencion"] in {"fuera_de_alcance", "respaldo"}
    assert cliente.llamadas == []


def test_p7_modelo_apagado_responde_con_reglas(error_conexion):
    cliente = ClienteFalso([error_conexion])
    salida = agente_con(cliente).responder("¿De qué trata el material NT20045?")
    assert contiene(salida["respuesta"], "tarifas")
    assert "no está disponible" in salida["diagnostico"]["aviso"]
    assert "Resumen del modelo" not in salida["respuesta"]


def test_p8_tiempo_agotado_no_bloquea(error_timeout, tmp_path):
    cliente = ClienteFalso([error_timeout])
    salida = agente_con(cliente, tmp_path).responder("Busca materiales sobre inundaciones")
    assert contiene(salida["respuesta"], "EN10388")
    assert "no respondió a tiempo" in salida["diagnostico"]["aviso"]
    assert (tmp_path / "incidentes.jsonl").read_text(encoding="utf-8").count("modelo_timeout") == 1


def test_p9_id_inventado_en_redaccion_se_descarta(tmp_path):
    cliente = ClienteFalso(["NT20045 trata del metro; ver también ZZ77777 en el minuto 00:59:59."])
    salida = agente_con(cliente, tmp_path).responder("¿De qué trata el material NT20045?")
    assert "ZZ77777" not in salida["respuesta"]
    tipos = [i["tipo"] for i in salida["diagnostico"]["incidentes"]]
    assert "cita_inventada" in tipos
    assert "ZZ77777" in (tmp_path / "incidentes.jsonl").read_text(encoding="utf-8")


def test_p9_id_inventado_en_plan_se_descarta(tmp_path):
    plan = {"accion": "resumen_material", "id": "XX12345", "tiempo": None, "terminos": [], "frase": None, "razon": "x"}
    cliente = ClienteFalso([plan])
    salida = agente_con(cliente, tmp_path).responder("Cuéntame algo del archivo")
    assert "XX12345" not in salida["respuesta"]
    assert any(i["tipo"] == "id_inventado" for i in salida["diagnostico"]["incidentes"])


def test_planeacion_reescribe_terminos_y_ejecuta_con_reglas():
    plan = {"accion": "buscar_por_tema", "id": None, "tiempo": None, "terminos": ["lluvias", "inundaciones"],
            "frase": None, "razon": "pregunta abierta sobre clima extremo"}
    cliente = ClienteFalso([plan, "EN10388 trata de lluvias e inundaciones en zonas bajas."])
    salida = agente_con(cliente).responder("Quiero ver qué tienen del temporal que dejó calles anegadas")
    assert salida["diagnostico"]["ruta"] == "planeacion"
    assert contiene(salida["respuesta"], "EN10388")
    assert cliente.llamadas[0]["esquema"] is not None


def test_plan_sin_resultados_con_id_valido_muestra_el_material():
    plan = {"accion": "buscar_por_persona", "id": "NT20045", "tiempo": None, "terminos": ["metro"],
            "frase": None, "razon": "funcionaria sin nombre"}
    cliente = ClienteFalso([plan, "NT20045 recoge la presentación de la ampliación del metro."])
    salida = agente_con(cliente).responder("¿Tienen algo de la funcionaria que habló del metro?")
    assert salida["diagnostico"]["intencion"] == "resumen_material"
    assert contiene(salida["respuesta"], "NT20045")
    assert salida["diagnostico"]["plan_ajustado"]


def test_planeacion_desactivada_usa_solo_reglas():
    cliente = ClienteFalso()
    salida = agente_con(cliente, planeacion_activa=False).responder("Quiero ver qué tienen del temporal")
    assert all(llamada["esquema"] is None for llamada in cliente.llamadas)
    assert salida["diagnostico"]["ruta"] != "planeacion"


def test_p5_imagen_coordinada_por_el_agente():
    cliente = ClienteFalso(["La escena coincide con NT20045, una conferencia de prensa del catálogo."])
    salida = agente_con(cliente).responder("¿Qué escena es esta imagen?", imagen_id="muestra_conferencia_prensa_1")
    diag = salida["diagnostico"]
    assert diag["intencion"] == "describir_imagen"
    assert diag["imagen"]["clase"] == "conferencia_prensa"
    assert contiene(salida["respuesta"], "NT20045")


def test_imagen_incierta_no_lista_materiales():
    salida = agente_simulado().responder("¿Qué escena es esta imagen?", imagen_id="muestra_deportes_estadio_2")
    assert contiene(salida["respuesta"], "No puedo asegurar")


def test_contexto_entre_turnos():
    agente = agente_simulado()
    agente.responder("¿De qué trata el NT20045?")
    salida = agente.responder("¿Y cuánto dura?")
    assert contiene(salida["respuesta"], "00:42:10")
