"""Cliente único del modelo: la «puerta» hacia vLLM (plan, sección 4).

Qué hace: es el ÚNICO módulo que habla con el servidor del modelo. Envía mensajes al endpoint
/chat/completions de vLLM (API compatible con OpenAI), aplica tiempo límite y reintento, y devuelve
el texto junto con los tokens de entrada y salida de la respuesta. Así los tokens se cuentan en un
solo lugar. También consulta /models y /metrics para la página de monitoreo, y baja o sube el modelo
de la GPU (/sleep, /wake_up, /is_sleeping) por encargo de gestor_modelo.py. Si tiene un gestor, antes
de cada llamada espera a que el modelo esté arriba.
Recibe: lista de mensajes {role, content}, límites de tokens y, opcionalmente, un esquema JSON.
Devuelve: RespuestaModelo o lanza ErrorModelo (tipo «timeout», «conexion», «http» o «formato»).
Se relaciona con config.py, agente.py y monitoreo.py. En modo «simulado» nadie lo llama.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field

import requests

from .config import CONFIG, Configuracion


class ErrorModelo(Exception):
    def __init__(self, tipo: str, mensaje: str) -> None:
        super().__init__(mensaje)
        self.tipo = tipo


@dataclass
class RespuestaModelo:
    texto: str
    tokens_entrada: int
    tokens_salida: int
    latencia_s: float
    modelo: str
    llamadas: int = 1
    extra: dict = field(default_factory=dict)

    @property
    def tokens_por_segundo(self) -> float:
        return round(self.tokens_salida / self.latencia_s, 2) if self.latencia_s > 0 else 0.0


class ClienteModelo:
    def __init__(self, config: Configuracion | None = None, sesion: requests.Session | None = None) -> None:
        self.config = config or CONFIG
        # Sin sesión compartida: la API atiende varios hilos y requests.Session no es segura entre hilos.
        self.http = sesion or requests
        # GestorModelo (opcional): baja el modelo tras la inactividad y lo sube antes de usarlo.
        self.gestor = None

    @property
    def url_raiz(self) -> str:
        # /metrics, /sleep, /wake_up e /is_sleeping cuelgan de la raíz del servidor, no de /v1.
        return self.url_base[:-3] if self.url_base.endswith("/v1") else self.url_base

    @property
    def url_base(self) -> str:
        return self.config.vllm_url_base.rstrip("/")

    def generar(self, mensajes: list[dict], max_tokens: int, esquema_json: dict | None = None,
                timeout: float | None = None) -> RespuestaModelo:
        """Pide una respuesta. Reintenta solo errores de conexión o 5xx; un tiempo agotado no se reintenta."""
        if self.gestor is None:
            return self._generar(mensajes, max_tokens, esquema_json, timeout)
        listo, espera = self.gestor.reservar(self.config.timeout_subida_modelo)
        if not listo:
            raise ErrorModelo("conexion", f"El modelo no terminó de subir a la GPU en {espera:.0f} s.")
        try:
            respuesta = self._generar(mensajes, max_tokens, esquema_json, timeout)
        finally:
            self.gestor.liberar()
        respuesta.extra["espera_subida_s"] = espera
        return respuesta

    def _generar(self, mensajes: list[dict], max_tokens: int, esquema_json: dict | None,
                 timeout: float | None) -> RespuestaModelo:
        cuerpo = {
            "model": self.config.vllm_modelo,
            "messages": mensajes,
            "temperature": self.config.temperatura,
            "max_tokens": max_tokens,
        }
        if esquema_json is not None:
            # vLLM acepta salida guiada con el formato de OpenAI.
            cuerpo["response_format"] = {"type": "json_schema",
                                         "json_schema": {"name": "plan", "schema": esquema_json}}
        limite = timeout if timeout is not None else self.config.timeout_modelo
        intentos = 1 + max(0, self.config.reintentos_modelo)
        ultimo: ErrorModelo | None = None
        for intento in range(intentos):
            inicio = time.perf_counter()
            try:
                http = self.http.post(f"{self.url_base}/chat/completions", json=cuerpo,
                                      timeout=(min(3.0, limite), limite))
            except requests.Timeout as error:
                raise ErrorModelo("timeout", f"El modelo no respondió en {limite:.0f} s.") from error
            except requests.ConnectionError as error:
                ultimo = ErrorModelo("conexion", "El servidor del modelo no está disponible.")
                ultimo.__cause__ = error
                time.sleep(0.5 * (intento + 1))
                continue
            latencia = time.perf_counter() - inicio
            if http.status_code >= 500:
                ultimo = ErrorModelo("http", f"El servidor del modelo respondió {http.status_code}.")
                continue
            if http.status_code >= 400:
                raise ErrorModelo("http", f"El servidor del modelo rechazó la petición ({http.status_code}): {http.text[:200]}")
            try:
                datos = http.json()
                texto = datos["choices"][0]["message"]["content"] or ""
                uso = datos.get("usage") or {}
            except (ValueError, KeyError, IndexError) as error:
                raise ErrorModelo("formato", "La respuesta del modelo no tiene el formato esperado.") from error
            return RespuestaModelo(
                texto=texto.strip(),
                tokens_entrada=int(uso.get("prompt_tokens", 0)),
                tokens_salida=int(uso.get("completion_tokens", 0)),
                latencia_s=round(latencia, 3),
                modelo=datos.get("model", self.config.vllm_modelo),
                llamadas=intento + 1,
                extra={"finish_reason": datos["choices"][0].get("finish_reason")},
            )
        raise ultimo or ErrorModelo("conexion", "El servidor del modelo no está disponible.")

    def modelos(self, timeout: float = 3.0) -> list[dict]:
        http = self.http.get(f"{self.url_base}/models", timeout=timeout)
        http.raise_for_status()
        return http.json().get("data", [])

    def metricas_prometheus(self, timeout: float = 3.0) -> str:
        http = self.http.get(f"{self.url_raiz}/metrics", timeout=timeout)
        http.raise_for_status()
        return http.text

    # Modo suspensión de vLLM (requiere --enable-sleep-mode y VLLM_SERVER_DEV_MODE=1 en el contenedor).
    def esta_dormido(self, timeout: float = 3.0) -> bool:
        http = self.http.get(f"{self.url_raiz}/is_sleeping", timeout=timeout)
        http.raise_for_status()
        return bool(http.json().get("is_sleeping"))

    def dormir(self, timeout: float = 120.0) -> None:
        """Baja el modelo de la GPU. «wait» deja terminar lo que esté en curso.

        Nivel 2 (por omisión): borra los pesos y la caché KV; no quedan copias en la RAM del equipo.
        Nivel 1: copia los pesos a la RAM del equipo (unos 8 GB) para subir más rápido.
        """
        nivel = 1 if self.config.nivel_suspension == 1 else 2
        http = self.http.post(f"{self.url_raiz}/sleep", params={"level": nivel, "mode": "wait"}, timeout=timeout)
        http.raise_for_status()

    def despertar(self, timeout: float = 120.0) -> None:
        """Sube el modelo. En nivel 2 reserva la memoria de los pesos, los relee del disco local y luego
        la caché KV; en nivel 1 basta con /wake_up (los pesos vuelven desde la RAM)."""
        if self.config.nivel_suspension != 1:
            self._post_dev("/wake_up", timeout, params={"tags": "weights"})
            self._post_dev("/collective_rpc", timeout, json={"method": "reload_weights"})
        http = self._post_dev("/wake_up", timeout)
        if http.json().get("status") != "awake":
            raise ErrorModelo("http", "El servidor del modelo no terminó de subir.")
        if self.config.nivel_suspension != 1:
            # La caché de prefijos apuntaba a bloques KV que se borraron al bajar.
            self._post_dev("/reset_prefix_cache", timeout)

    def _post_dev(self, ruta: str, timeout: float, **kwargs):
        http = self.http.post(f"{self.url_raiz}{ruta}", timeout=timeout, **kwargs)
        http.raise_for_status()
        return http
