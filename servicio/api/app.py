"""API Flask del asistente (fase final).

Qué hace: expone el agente y el monitoreo por HTTP dentro de la red interna «privada» de Docker, que
no tiene salida a internet ni puertos en el equipo. Solo la interfaz Streamlit le hace peticiones.
Protección: clave en el encabezado X-API-Key, límite de peticiones por IP, CORS restringido y
tamaño máximo de mensaje.
Inactividad: cada mensaje del chat renueva el plazo del gestor del modelo (gestor_modelo.py). Tras
MODELO_INACTIVIDAD_S sin mensajes (10 min) el modelo se baja de la GPU; el siguiente mensaje lo sube.
Endpoints:
  GET  /api/salud                     estado del servicio (sin clave)
  POST /api/chat                      {mensaje, sesion, imagen_id?} -> respuesta y diagnóstico
  POST /api/sesion/reiniciar          {sesion}
  GET  /api/muestras                  imágenes de muestra del clasificador visual
  GET  /api/monitoreo/resumen         modelo en uso, servidor, verificación local y GPU actual
  GET  /api/monitoreo/gpu?segundos=N  serie de utilización y VRAM con marcas de consultas
  GET  /api/monitoreo/consultas       consultas e incidentes recientes
Recibe: JSON. Devuelve: JSON; los errores son 4xx/5xx con {"error": "..."}.
Se relaciona con catalogacion/agente.py, catalogacion/monitoreo.py y catalogacion/config.py.
"""
from __future__ import annotations

import hmac
import threading
import time
from collections import OrderedDict, defaultdict, deque
from functools import wraps

from flask import Flask, jsonify, request
from flask_cors import CORS

from catalogacion.agente import Agente
from catalogacion.clasificadores import muestras_visuales
from catalogacion.cliente_modelo import ClienteModelo
from catalogacion.config import Configuracion, cargar_config
from catalogacion.gestor_modelo import GestorModelo
from catalogacion.monitoreo import (MuestreadorGPU, RegistroConsultas, leer_metricas_vllm,
                                    verificacion_local)

MAX_SESIONES = 200


class LimitadorPeticiones:
    """Ventana deslizante por IP. En memoria: basta para una demostración con un solo proceso."""

    def __init__(self, limite: int, ventana_s: int) -> None:
        self.limite, self.ventana = limite, ventana_s
        self.registro: dict[str, deque] = defaultdict(deque)
        self.candado = threading.Lock()

    def permitir(self, clave: str) -> bool:
        ahora = time.time()
        with self.candado:
            cola = self.registro[clave]
            while cola and cola[0] <= ahora - self.ventana:
                cola.popleft()
            if len(cola) >= self.limite:
                return False
            cola.append(ahora)
            return True


def crear_app(config: Configuracion | None = None, cliente: ClienteModelo | None = None,
              muestreador: MuestreadorGPU | None = None, gestor: GestorModelo | None = None) -> Flask:
    config = config or cargar_config()
    app = Flask(__name__)
    app.json.ensure_ascii = False
    app.config["MAX_CONTENT_LENGTH"] = 64 * 1024
    CORS(app, resources={r"/api/*": {"origins": config.cors_origenes}}, allow_headers=["Content-Type", "X-API-Key"])

    gpu = muestreador or MuestreadorGPU()
    if config.monitoreo_gpu and muestreador is None:
        gpu.iniciar()
    registro = RegistroConsultas(gpu, config.registros_dir)
    cliente = cliente if cliente is not None else (ClienteModelo(config) if config.usa_modelo else None)
    if gestor is None and isinstance(cliente, ClienteModelo) and config.modelo_inactividad_s > 0:
        gestor = GestorModelo(cliente, inactividad_s=config.modelo_inactividad_s,
                              ruta_eventos=config.registros_dir / "eventos_modelo.jsonl", lectura_gpu=gpu.ultima)
        gestor.iniciar()
    if gestor is not None and cliente is not None:
        cliente.gestor = gestor
    sesiones: OrderedDict[str, tuple[Agente, threading.Lock]] = OrderedDict()
    candado_sesiones = threading.Lock()
    # Dos límites: el chat (usa la GPU) es estricto; las lecturas de monitoreo, que la página
    # pide cada pocos segundos, tienen un límite más amplio.
    limitador_chat = LimitadorPeticiones(config.limite_peticiones, config.ventana_limite_s)
    limitador_lecturas = LimitadorPeticiones(config.limite_lecturas, config.ventana_limite_s)
    app.extensions["catalogacion"] = {"config": config, "registro": registro, "gpu": gpu, "sesiones": sesiones,
                                      "gestor": gestor}

    def error(codigo: int, mensaje: str):
        return jsonify({"error": mensaje}), codigo

    def protegido(funcion):
        @wraps(funcion)
        def envoltura(*args, **kwargs):
            if not config.api_clave:
                return error(503, "La API no tiene clave configurada (API_CLAVE).")
            clave = request.headers.get("X-API-Key", "")
            if not hmac.compare_digest(clave, config.api_clave):
                return error(401, "Falta la clave de la API o no es válida (encabezado X-API-Key).")
            ip = request.remote_addr or "desconocida"
            limitador = limitador_chat if request.endpoint in {"chat", "reiniciar"} else limitador_lecturas
            if not limitador.permitir(ip):
                return error(429, "Demasiadas peticiones. Espera un momento e inténtalo de nuevo.")
            return funcion(*args, **kwargs)
        return envoltura

    def agente_de(sesion: str) -> tuple[Agente, threading.Lock]:
        with candado_sesiones:
            if sesion not in sesiones:
                sesiones[sesion] = (Agente(cliente=cliente, registro=registro, config=config), threading.Lock())
                while len(sesiones) > MAX_SESIONES:
                    sesiones.popitem(last=False)
            sesiones.move_to_end(sesion)
            return sesiones[sesion]

    @app.errorhandler(413)
    def demasiado_grande(_):
        return error(413, "La petición es demasiado grande.")

    @app.errorhandler(404)
    def no_encontrado(_):
        return error(404, "Ruta no encontrada.")

    @app.errorhandler(405)
    def metodo(_):
        return error(405, "Método no permitido.")

    @app.get("/api/salud")
    def salud():
        estado_modelo = "no se usa (modo simulado)"
        if cliente is not None:
            try:
                cliente.modelos(timeout=2)
                estado_modelo = "disponible"
            except Exception:  # noqa: BLE001 - cualquier fallo es «no disponible»
                estado_modelo = "no disponible"
            if estado_modelo == "disponible" and gestor is not None:
                estado_gpu = gestor.estado()["estado"]
                if estado_gpu in ("dormido", "bajando"):
                    estado_modelo = "en reposo (fuera de la GPU; sube con la próxima consulta)"
                elif estado_gpu == "subiendo":
                    estado_modelo = "subiendo a la GPU"
        return jsonify({"estado": "ok", "modo_modelo": config.modo_modelo, "modelo": config.vllm_modelo,
                        "estado_modelo": estado_modelo, "planeacion_activa": config.planeacion_activa})

    @app.post("/api/chat")
    @protegido
    def chat():
        cuerpo = request.get_json(silent=True)
        if not isinstance(cuerpo, dict):
            return error(400, "El cuerpo debe ser un JSON con el campo «mensaje».")
        mensaje = cuerpo.get("mensaje")
        imagen_id = cuerpo.get("imagen_id") or None
        if not isinstance(mensaje, str) or not mensaje.strip():
            if not imagen_id:
                return error(400, "El campo «mensaje» es obligatorio y no puede estar vacío.")
            mensaje = "¿Qué escena es esta imagen?"
        if len(mensaje) > config.max_caracteres:
            return error(413, f"El mensaje supera {config.max_caracteres} caracteres.")
        if imagen_id is not None and not isinstance(imagen_id, str):
            return error(400, "«imagen_id» debe ser texto.")
        sesion = str(cuerpo.get("sesion") or "anonima")[:64]
        if gestor is not None:
            # Actividad del chat: renueva los 10 min y, si el modelo estaba abajo, empieza a subirlo ya.
            gestor.registrar_actividad()
        agente, candado = agente_de(sesion)
        with candado:
            marca = registro.iniciar_consulta()
            resultado = agente.responder(mensaje.strip(), imagen_id=imagen_id)
            diag = resultado["diagnostico"]
            uso = diag["uso_modelo"]
            consulta = registro.cerrar_consulta(marca, {
                "sesion": sesion, "mensaje": mensaje[:200], "imagen": imagen_id, "intencion": diag["intencion"],
                "ruta": diag["ruta"], "modelo": diag["modelo"], "llamadas_modelo": uso["llamadas"],
                "tokens_entrada": uso["tokens_entrada"], "tokens_salida": uso["tokens_salida"],
                "tokens_total": uso["tokens_total"], "latencia_modelo_s": uso["latencia_modelo_s"],
                "tokens_por_segundo": uso["tokens_por_segundo"], "aviso": diag["aviso"],
                "incidentes": len(diag["incidentes"]),
            })
        return jsonify({"respuesta": resultado["respuesta"], "diagnostico": diag, "consulta": consulta})

    @app.post("/api/sesion/reiniciar")
    @protegido
    def reiniciar():
        cuerpo = request.get_json(silent=True) or {}
        sesion = str(cuerpo.get("sesion") or "anonima")[:64]
        with candado_sesiones:
            sesiones.pop(sesion, None)
        return jsonify({"sesion": sesion, "reiniciada": True})

    @app.get("/api/muestras")
    @protegido
    def muestras():
        return jsonify([{"id": m["id"], "archivo": m["archivo"], "clase_real": m.get("clase_real")} for m in muestras_visuales()])

    @app.get("/api/monitoreo/resumen")
    @protegido
    def monitoreo_resumen():
        modelo = {"nombre": config.vllm_modelo, "origen": config.vllm_modelo_origen,
                  "cuantizacion": config.vllm_cuantizacion, "modo": config.modo_modelo, "estado": "no se usa (modo simulado)",
                  "contexto_maximo": None}
        servidor = {"disponible": False}
        if cliente is not None:
            try:
                lista = cliente.modelos(timeout=2)
                elegido = next((m for m in lista if m.get("id") == config.vllm_modelo), lista[0] if lista else {})
                modelo.update({"estado": "en línea", "contexto_maximo": elegido.get("max_model_len"),
                               "raiz": elegido.get("root")})
                servidor = {"disponible": True, **leer_metricas_vllm(cliente.metricas_prometheus(timeout=2))}
            except Exception as exc:  # noqa: BLE001
                modelo["estado"] = "fuera de línea"
                servidor = {"disponible": False, "error": str(exc)[:200]}
        modelo["suspension"] = gestor.estado() if gestor is not None else None
        return jsonify({"modelo": modelo, "servidor": servidor, "local": verificacion_local(config),
                        "gpu": {"disponible": gpu.disponible, "nombre": gpu.nombre, "ultima": gpu.ultima(),
                                "error": gpu.error}})

    @app.get("/api/monitoreo/gpu")
    @protegido
    def monitoreo_gpu():
        segundos = max(10, min(3600, request.args.get("segundos", default=300, type=int)))
        desde = time.time() - segundos
        marcas = [{"id": c["id"], "inicio": c["inicio"], "fin": c["fin"], "mensaje": c["mensaje"][:40]}
                  for c in registro.lista(200) if c["fin"] >= desde]
        return jsonify({"muestras": gpu.ventana(desde), "consultas": marcas})

    @app.get("/api/monitoreo/consultas")
    @protegido
    def monitoreo_consultas():
        n = max(1, min(200, request.args.get("n", default=50, type=int)))
        return jsonify({"consultas": registro.lista(n), "incidentes": registro.lista_incidentes(n)})

    return app


def crear_app_gunicorn() -> Flask:
    """Punto de entrada de gunicorn: «gunicorn 'api.app:crear_app_gunicorn()'»."""
    return crear_app()


if __name__ == "__main__":
    crear_app().run(host="127.0.0.1", port=5000)
