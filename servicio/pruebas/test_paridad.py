"""Paridad del motor Python con la maqueta JavaScript (etapa 0: no se migra sobre algo roto).

Qué hace: recorre las 13 conversaciones de src/tests/casosPrueba.json con el detector «reglas»
(como el Avance 1) y comprueba que el SVM en Python dé las mismas clases que paridad.json.
Se relaciona con catalogacion/agente.py y catalogacion/clasificadores.py.
"""
from __future__ import annotations

import pytest

from catalogacion.agente import Agente
from catalogacion.clasificadores import ClasificadorIntenciones
from conftest import cargar_json, configuracion, contiene, ruta_datos

CASOS = cargar_json(ruta_datos("casosPrueba.json"))


@pytest.mark.parametrize("caso", CASOS, ids=lambda c: f"caso{c['id']}")
def test_conversaciones_avance1(caso):
    agente = Agente(cliente=None, config=configuracion(modo_modelo="simulado"), detector="reglas")
    for turno in caso["turnos"]:
        salida = agente.responder(turno["usuario"])
        assert salida["diagnostico"]["intencion"] == turno["intencionEsperada"], salida
        for fragmento in turno["respuestaDebeContener"]:
            assert contiene(salida["respuesta"], fragmento), (fragmento, salida["respuesta"])
        for fragmento in turno.get("respuestaNoDebeContener", []):
            assert not contiene(salida["respuesta"], fragmento), (fragmento, salida["respuesta"])


def test_svm_igual_que_python_de_entrenamiento():
    clasificador = ClasificadorIntenciones()
    paridad = cargar_json(ruta_datos("paridad.json"))
    for caso in paridad:
        resultado = clasificador.clasificar(caso["texto"])
        assert resultado["tokens"] == caso["tokens"], caso["texto"]
        assert resultado["intencion"] == caso["clase"], caso["texto"]
        assert abs(max(caso["puntajes"]) - resultado["puntaje"]) < 1e-3
