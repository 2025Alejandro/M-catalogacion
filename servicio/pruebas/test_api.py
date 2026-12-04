"""Pruebas de la API Flask (P10 y protección de la API).

Qué hace: comprueba clave en encabezado, errores 4xx con mensaje, límite de peticiones, CORS
restringido, chat de punta a punta y endpoints de monitoreo, sin GPU (cliente falso).
Se relaciona con api/app.py y conftest.py.
"""
from __future__ import annotations

import pytest

from api.app import crear_app
from catalogacion.monitoreo import MuestreadorGPU
from conftest import ClienteFalso, configuracion

CLAVE = {"X-API-Key": "clave-de-prueba"}


@pytest.fixture
def cliente_http(tmp_path):
    config = configuracion(modo_modelo="vllm", registros_dir=tmp_path, limite_peticiones=50)
    app = crear_app(config=config, cliente=ClienteFalso(), muestreador=MuestreadorGPU())
    return app.test_client()


def test_salud_sin_clave(cliente_http):
    r = cliente_http.get("/api/salud")
    assert r.status_code == 200 and r.json["estado"] == "ok"


@pytest.mark.parametrize("cuerpo,encabezados,codigo", [
    ({"mensaje": "Hola"}, {}, 401),                                # sin clave
    ({"mensaje": "Hola"}, {"X-API-Key": "otra"}, 401),             # clave equivocada
    (None, CLAVE, 400),                                            # petición vacía
    ({"mensaje": "   "}, CLAVE, 400),                              # mensaje vacío
    ({"mensaje": "x" * 5000}, CLAVE, 413),                         # mensaje demasiado largo
    ({"mensaje": "Hola", "imagen_id": 3}, CLAVE, 400),             # tipo inválido
])
def test_p10_errores_4xx_con_mensaje(cliente_http, cuerpo, encabezados, codigo):
    r = cliente_http.post("/api/chat", json=cuerpo, headers=encabezados) if cuerpo is not None else \
        cliente_http.post("/api/chat", data="", headers={**encabezados, "Content-Type": "application/json"})
    assert r.status_code == codigo
    assert r.json["error"]


def test_chat_de_punta_a_punta(cliente_http):
    r = cliente_http.post("/api/chat", json={"mensaje": "¿De qué trata el material NT20045?", "sesion": "s1"}, headers=CLAVE)
    assert r.status_code == 200
    assert "NT20045" in r.json["respuesta"]
    assert r.json["consulta"]["tokens_entrada"] == 120
    consultas = cliente_http.get("/api/monitoreo/consultas", headers=CLAVE).json["consultas"]
    assert consultas[-1]["intencion"] == "resumen_material"


def test_sesiones_independientes_y_reinicio(cliente_http):
    cliente_http.post("/api/chat", json={"mensaje": "¿De qué trata el NT20045?", "sesion": "a"}, headers=CLAVE)
    r = cliente_http.post("/api/chat", json={"mensaje": "¿Y cuánto dura?", "sesion": "a"}, headers=CLAVE)
    assert "00:42:10" in r.json["respuesta"]
    cliente_http.post("/api/sesion/reiniciar", json={"sesion": "a"}, headers=CLAVE)
    r = cliente_http.post("/api/chat", json={"mensaje": "¿Y cuánto dura?", "sesion": "a"}, headers=CLAVE)
    assert "00:42:10" not in r.json["respuesta"]


def test_limite_de_peticiones(tmp_path):
    config = configuracion(modo_modelo="simulado", registros_dir=tmp_path, limite_peticiones=3)
    http = crear_app(config=config, muestreador=MuestreadorGPU()).test_client()
    codigos = [http.post("/api/chat", json={"mensaje": "Hola"}, headers=CLAVE).status_code for _ in range(4)]
    assert codigos == [200, 200, 200, 429]
    # Las lecturas de monitoreo tienen su propio límite y siguen respondiendo.
    assert http.get("/api/monitoreo/consultas", headers=CLAVE).status_code == 200


def test_cors_restringido(cliente_http):
    permitido = cliente_http.get("/api/salud", headers={"Origin": "http://localhost:8501"})
    ajeno = cliente_http.get("/api/salud", headers={"Origin": "https://sitio-ajeno.example"})
    assert permitido.headers.get("Access-Control-Allow-Origin") == "http://localhost:8501"
    assert "Access-Control-Allow-Origin" not in ajeno.headers


def test_monitoreo_resumen(cliente_http):
    r = cliente_http.get("/api/monitoreo/resumen", headers=CLAVE).json
    assert r["modelo"]["estado"] == "en línea"
    assert r["servidor"]["vllm:prompt_tokens_total"] == 240.0
    assert r["local"]["sin_claves_externas"] is True


def test_imagen_y_muestras(cliente_http):
    muestras = cliente_http.get("/api/muestras", headers=CLAVE).json
    assert len(muestras) == 12
    r = cliente_http.post("/api/chat", json={"mensaje": "", "imagen_id": "muestra_conferencia_prensa_1"}, headers=CLAVE)
    assert r.status_code == 200 and r.json["diagnostico"]["intencion"] == "describir_imagen"


def test_api_sin_clave_configurada(tmp_path):
    config = configuracion(api_clave="", registros_dir=tmp_path)
    http = crear_app(config=config, muestreador=MuestreadorGPU()).test_client()
    assert http.post("/api/chat", json={"mensaje": "Hola"}, headers=CLAVE).status_code == 503


def test_sin_ruta_a_internet(tmp_path):
    from catalogacion.monitoreo import sin_ruta_a_internet
    cabecera = "Iface\tDestination\tGateway \tFlags\tRefCnt\tUse\tMetric\tMask\t\tMTU\tWindow\tIRTT\n"
    con_salida = tmp_path / "con"
    con_salida.write_text(cabecera + "eth0\t00000000\t010013AC\t0003\t0\t0\t0\t00000000\t0\t0\t0\n"
                          "eth0\t000013AC\t00000000\t0001\t0\t0\t0\t0000FFFF\t0\t0\t0\n")
    sin_salida = tmp_path / "sin"
    sin_salida.write_text(cabecera + "eth0\t000013AC\t00000000\t0001\t0\t0\t0\t0000FFFF\t0\t0\t0\n")
    assert sin_ruta_a_internet(con_salida) is False
    assert sin_ruta_a_internet(sin_salida) is True
    assert sin_ruta_a_internet(tmp_path / "no_existe") is None
