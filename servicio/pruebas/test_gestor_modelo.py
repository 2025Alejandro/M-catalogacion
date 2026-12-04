"""Pruebas del gestor de inactividad del modelo (sin GPU ni red).

Qué comprueba: que el modelo se baja tras 10 min sin chat, que no se baja antes ni con una llamada en
curso, que un mensaje lo sube y renueva el plazo, que una consulta espera a que suba, y que la API
cuenta cada mensaje del chat como actividad.
Usa un reloj controlado (no espera 10 min reales) y un servidor falso con dormir/despertar.
Se relaciona con catalogacion/gestor_modelo.py, catalogacion/cliente_modelo.py y api/app.py.
"""
from __future__ import annotations

import threading
import time

from conftest import ClienteFalso, configuracion

from api.app import crear_app
from catalogacion.gestor_modelo import GestorModelo
from catalogacion.monitoreo import MuestreadorGPU

DIEZ_MIN = 600
CLAVE = {"X-API-Key": "clave-de-prueba"}


class Reloj:
    def __init__(self) -> None:
        self.t = 1_000_000.0

    def __call__(self) -> float:
        return self.t

    def avanzar(self, segundos: float) -> None:
        self.t += segundos


class ServidorFalso:
    """Imita /sleep, /wake_up e /is_sleeping de vLLM."""

    def __init__(self, demora_subida: float = 0.0) -> None:
        self.dormido = False
        self.demora_subida = demora_subida
        self.bajadas = 0
        self.subidas = 0

    def esta_dormido(self) -> bool:
        return self.dormido

    def dormir(self) -> None:
        self.dormido, self.bajadas = True, self.bajadas + 1

    def despertar(self) -> None:
        time.sleep(self.demora_subida)
        self.dormido, self.subidas = False, self.subidas + 1


def nuevo_gestor(demora_subida: float = 0.0):
    reloj, servidor = Reloj(), ServidorFalso(demora_subida)
    gestor = GestorModelo(servidor, inactividad_s=DIEZ_MIN, reloj=reloj)
    gestor.sincronizar()
    return gestor, servidor, reloj


def esperar_estado(gestor, estado, limite=3.0):
    fin = time.time() + limite
    while time.time() < fin:
        if gestor.estado()["estado"] == estado:
            return True
        time.sleep(0.01)
    return False


def test_no_baja_antes_de_10_minutos():
    gestor, servidor, reloj = nuevo_gestor()
    reloj.avanzar(DIEZ_MIN - 1)
    gestor.revisar()
    assert servidor.bajadas == 0 and gestor.estado()["estado"] == "activo"
    assert gestor.estado()["segundos_para_bajar"] == 1.0


def test_baja_tras_10_minutos_sin_chat():
    gestor, servidor, reloj = nuevo_gestor()
    reloj.avanzar(DIEZ_MIN)
    gestor.revisar()
    assert servidor.bajadas == 1 and servidor.dormido
    estado = gestor.estado()
    assert estado["estado"] == "dormido" and estado["eventos"][-1]["evento"] == "bajado"


def test_actividad_renueva_el_plazo():
    gestor, servidor, reloj = nuevo_gestor()
    reloj.avanzar(DIEZ_MIN - 60)
    gestor.registrar_actividad()          # un mensaje a los 9 min
    reloj.avanzar(DIEZ_MIN - 1)           # 9:59 después de ese mensaje
    gestor.revisar()
    assert servidor.bajadas == 0
    reloj.avanzar(1)                      # 10:00 sin chat
    gestor.revisar()
    assert servidor.bajadas == 1


def test_mensaje_sube_el_modelo_y_queda_10_minutos():
    gestor, servidor, reloj = nuevo_gestor()
    reloj.avanzar(DIEZ_MIN)
    gestor.revisar()
    assert servidor.dormido
    gestor.registrar_actividad()          # llega un mensaje: sube en segundo plano
    assert esperar_estado(gestor, "activo")
    assert servidor.subidas == 1 and not servidor.dormido
    assert gestor.estado()["eventos"][-1]["evento"] == "subido"
    reloj.avanzar(DIEZ_MIN - 1)
    gestor.revisar()
    assert not servidor.dormido           # en espera (standby) los 10 min
    reloj.avanzar(1)
    gestor.revisar()
    assert servidor.dormido and servidor.bajadas == 2


def test_no_baja_con_una_llamada_en_curso():
    gestor, servidor, reloj = nuevo_gestor()
    listo, _ = gestor.reservar(timeout=1)
    assert listo
    reloj.avanzar(DIEZ_MIN * 2)
    gestor.revisar()
    assert servidor.bajadas == 0
    gestor.liberar()                      # al terminar la llamada, cuenta como actividad
    gestor.revisar()
    assert servidor.bajadas == 0
    reloj.avanzar(DIEZ_MIN)
    gestor.revisar()
    assert servidor.bajadas == 1


def test_consulta_espera_a_que_suba():
    gestor, servidor, reloj = nuevo_gestor(demora_subida=0.3)
    reloj.avanzar(DIEZ_MIN)
    gestor.revisar()
    listo, espera = gestor.reservar(timeout=5)
    assert listo and not servidor.dormido and espera >= 0.25
    gestor.liberar()


def test_consulta_no_espera_mas_del_limite():
    gestor, servidor, reloj = nuevo_gestor(demora_subida=1.0)
    reloj.avanzar(DIEZ_MIN)
    gestor.revisar()
    listo, espera = gestor.reservar(timeout=0.2)
    assert not listo and espera < 0.5
    assert esperar_estado(gestor, "activo")   # la subida sigue y termina sola


def test_desactivado_con_cero():
    servidor, reloj = ServidorFalso(), Reloj()
    gestor = GestorModelo(servidor, inactividad_s=0, reloj=reloj)
    gestor.sincronizar()
    reloj.avanzar(DIEZ_MIN * 10)
    gestor.revisar()
    assert servidor.bajadas == 0


def test_servidor_apagado_no_rompe_el_gestor():
    class Apagado(ServidorFalso):
        def esta_dormido(self):
            raise ConnectionError("vllm detenido")

    gestor = GestorModelo(Apagado(), inactividad_s=DIEZ_MIN, reloj=Reloj())
    assert gestor.sincronizar() == "desconocido"
    listo, _ = gestor.reservar(timeout=0.1)   # deja pasar: el cliente informará el error real
    assert listo


def test_api_cuenta_cada_mensaje_como_actividad(tmp_path):
    gestor, servidor, reloj = nuevo_gestor()
    reloj.avanzar(DIEZ_MIN)
    gestor.revisar()
    assert servidor.dormido
    config = configuracion(modo_modelo="vllm", registros_dir=tmp_path)
    http = crear_app(config=config, cliente=ClienteFalso(), muestreador=MuestreadorGPU(), gestor=gestor).test_client()
    # Una consulta que se resuelve solo con reglas también es actividad: el modelo sube igual.
    r = http.post("/api/chat", json={"mensaje": "¿Qué es el material NT20045?", "sesion": "s"}, headers=CLAVE)
    assert r.status_code == 200
    assert esperar_estado(gestor, "activo") and servidor.subidas == 1
    resumen = http.get("/api/monitoreo/resumen", headers=CLAVE).json
    assert resumen["modelo"]["suspension"]["estado"] == "activo"
    assert resumen["modelo"]["suspension"]["segundos_para_bajar"] == DIEZ_MIN


def test_monitoreo_no_cuenta_como_actividad(tmp_path):
    gestor, servidor, reloj = nuevo_gestor()
    config = configuracion(modo_modelo="vllm", registros_dir=tmp_path)
    http = crear_app(config=config, cliente=ClienteFalso(), muestreador=MuestreadorGPU(), gestor=gestor).test_client()
    reloj.avanzar(DIEZ_MIN - 5)
    for _ in range(3):
        http.get("/api/monitoreo/resumen", headers=CLAVE)
        http.get("/api/salud")
    reloj.avanzar(5)
    gestor.revisar()
    assert servidor.dormido


def test_cliente_real_espera_la_subida_antes_de_generar(tmp_path):
    """ClienteModelo.generar reserva el modelo en el gestor antes de llamar a vLLM."""
    from catalogacion.cliente_modelo import ClienteModelo

    class Http:
        def __init__(self, servidor):
            self.servidor = servidor

        def post(self, url, json=None, timeout=None, **_):
            assert not self.servidor.dormido, "se llamó al modelo mientras estaba abajo"

            class R:
                status_code = 200

                def json(self_inner):
                    return {"model": "gemma-3-12b-it", "choices": [{"message": {"content": "hola"}, "finish_reason": "stop"}],
                            "usage": {"prompt_tokens": 5, "completion_tokens": 1}}
            return R()

    gestor, servidor, reloj = nuevo_gestor(demora_subida=0.2)
    reloj.avanzar(DIEZ_MIN)
    gestor.revisar()
    cliente = ClienteModelo(configuracion(modo_modelo="vllm"), sesion=Http(servidor))
    cliente.gestor = gestor
    respuesta = cliente.generar([{"role": "user", "content": "hola"}], max_tokens=5)
    assert respuesta.texto == "hola" and respuesta.extra["espera_subida_s"] >= 0.15
    assert gestor.estado()["llamadas_en_curso"] == 0


class HttpGrabador:
    """Registra las llamadas HTTP del cliente a los endpoints de suspensión de vLLM."""

    def __init__(self) -> None:
        self.llamadas: list[tuple[str, dict]] = []

    def post(self, url, timeout=None, params=None, json=None, **_):
        self.llamadas.append((url.split("8000")[-1], params or json or {}))

        class R:
            def raise_for_status(self_inner):
                return None

            def json(self_inner):
                return {"status": "awake"}
        return R()


def test_nivel_2_no_deja_pesos_en_ram_y_los_relee_al_subir():
    from catalogacion.cliente_modelo import ClienteModelo

    http = HttpGrabador()
    cliente = ClienteModelo(configuracion(modo_modelo="vllm", nivel_suspension=2), sesion=http)
    cliente.dormir()
    assert http.llamadas[0] == ("/sleep", {"level": 2, "mode": "wait"})
    http.llamadas.clear()
    cliente.despertar()
    assert [ruta for ruta, _ in http.llamadas] == ["/wake_up", "/collective_rpc", "/wake_up", "/reset_prefix_cache"]
    assert http.llamadas[0][1] == {"tags": "weights"}
    assert http.llamadas[1][1] == {"method": "reload_weights"}


def test_nivel_1_sigue_disponible():
    from catalogacion.cliente_modelo import ClienteModelo

    http = HttpGrabador()
    cliente = ClienteModelo(configuracion(modo_modelo="vllm", nivel_suspension=1), sesion=http)
    cliente.dormir()
    cliente.despertar()
    assert [ruta for ruta, _ in http.llamadas] == ["/sleep", "/wake_up"]
    assert http.llamadas[0][1]["level"] == 1


def test_hilos_concurrentes_no_bajan_a_mitad_de_llamada():
    gestor, servidor, reloj = nuevo_gestor()
    errores = []

    def llamada():
        listo, _ = gestor.reservar(timeout=2)
        if not listo or servidor.dormido:
            errores.append("modelo abajo durante la llamada")
        time.sleep(0.05)
        if servidor.dormido:
            errores.append("se bajó a mitad de la llamada")
        gestor.liberar()

    hilos = [threading.Thread(target=llamada) for _ in range(5)]
    reloj.avanzar(DIEZ_MIN * 2)
    for h in hilos:
        h.start()
    for _ in range(10):
        gestor.revisar()
        time.sleep(0.01)
    for h in hilos:
        h.join()
    assert not errores
