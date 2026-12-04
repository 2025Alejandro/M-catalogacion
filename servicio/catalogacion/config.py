"""Configuración única del servicio.

Qué hace: lee las variables de entorno una sola vez y las expone como un objeto inmutable.
La opción MODO_MODELO decide si el chat usa el modo simulado (solo reglas, sin modelo) o el
modelo local servido por vLLM. Cambiarla no requiere tocar la interfaz: es la «bandera de
retroceso» del plan (sección 2, decisión 4).
Recibe: variables de entorno (ver .env.example en la raíz).
Devuelve: CONFIG, instancia de Configuracion.
Se relaciona con cliente_modelo.py, agente.py, monitoreo.py y api/app.py.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

RAIZ_REPO = Path(__file__).resolve().parents[2]


def _bool(nombre: str, defecto: bool) -> bool:
    valor = os.environ.get(nombre)
    if valor is None:
        return defecto
    return valor.strip().lower() in {"1", "true", "si", "sí", "yes", "on"}


def _lista(nombre: str, defecto: str) -> list[str]:
    return [parte.strip() for parte in os.environ.get(nombre, defecto).split(",") if parte.strip()]


@dataclass(frozen=True)
class Configuracion:
    # «simulado»: solo reglas (sin modelo). «vllm»: Gemma 3 servido localmente con vLLM.
    modo_modelo: str = field(default_factory=lambda: os.environ.get("MODO_MODELO", "simulado").lower())
    # Etapa 5: si la planeación falla en la demostración se apaga y quedan solo las reglas
    # (y la redacción del modelo).
    planeacion_activa: bool = field(default_factory=lambda: _bool("PLANEACION_ACTIVA", True))

    # Servidor OpenAI-compatible de vLLM. Dentro de Docker se llega por la red interna «privada»
    # (sin salida a internet); no tiene puertos publicados en el equipo.
    vllm_url_base: str = field(default_factory=lambda: os.environ.get("VLLM_URL_BASE", "http://127.0.0.1:8000/v1"))
    vllm_modelo: str = field(default_factory=lambda: os.environ.get("VLLM_MODELO", "gemma-3-12b-it"))
    vllm_modelo_origen: str = field(default_factory=lambda: os.environ.get(
        "VLLM_MODELO_ORIGEN", "RedHatAI/gemma-3-12b-it-quantized.w4a16"))
    vllm_cuantizacion: str = field(default_factory=lambda: os.environ.get("VLLM_CUANTIZACION", "W4A16 (pesos 4 bits, activaciones 16 bits)"))
    vllm_sin_conexion: bool = field(default_factory=lambda: _bool("VLLM_SIN_CONEXION", True))

    temperatura: float = field(default_factory=lambda: float(os.environ.get("TEMPERATURA", "0.1")))
    max_tokens_redaccion: int = field(default_factory=lambda: int(os.environ.get("MAX_TOKENS_REDACCION", "160")))
    max_tokens_plan: int = field(default_factory=lambda: int(os.environ.get("MAX_TOKENS_PLAN", "256")))
    # Tiempo límite (segundos) y reintentos ante errores de conexión o 5xx.
    timeout_modelo: float = field(default_factory=lambda: float(os.environ.get("TIMEOUT_MODELO", "30")))
    reintentos_modelo: int = field(default_factory=lambda: int(os.environ.get("REINTENTOS_MODELO", "1")))
    # Inactividad: sin mensajes del chat durante MODELO_INACTIVIDAD_S segundos (10 min), la API baja el
    # modelo de la GPU; el siguiente mensaje lo vuelve a subir. 0 lo desactiva (el modelo queda siempre arriba).
    modelo_inactividad_s: float = field(default_factory=lambda: float(os.environ.get("MODELO_INACTIVIDAD_S", "600")))
    # Cuánto espera una consulta a que el modelo termine de subir antes de responder solo con reglas.
    timeout_subida_modelo: float = field(default_factory=lambda: float(os.environ.get("TIMEOUT_SUBIDA_MODELO", "60")))
    # Cómo se baja el modelo: 2 = borra los pesos y al subir los relee del disco local (no ocupa RAM
    # mientras está abajo); 1 = guarda los pesos en la RAM del equipo (sube más rápido, ~8 GB de RAM).
    nivel_suspension: int = field(default_factory=lambda: int(os.environ.get("NIVEL_SUSPENSION_MODELO", "2")))

    # Primer filtro: SVM del Avance 2. Por debajo de este margen la consulta se considera dudosa.
    umbral_margen_svm: float = field(default_factory=lambda: float(os.environ.get("UMBRAL_MARGEN_SVM", "0.35")))
    umbral_visual: float = field(default_factory=lambda: float(os.environ.get("UMBRAL_VISUAL", "0.50")))

    # API: clave en encabezado, CORS restringido y límite de peticiones.
    api_clave: str = field(default_factory=lambda: os.environ.get("API_CLAVE", ""))
    cors_origenes: list[str] = field(default_factory=lambda: _lista(
        "CORS_ORIGENES", "http://localhost:8501,http://127.0.0.1:8501"))
    limite_peticiones: int = field(default_factory=lambda: int(os.environ.get("LIMITE_PETICIONES", "30")))
    limite_lecturas: int = field(default_factory=lambda: int(os.environ.get("LIMITE_LECTURAS", "240")))
    ventana_limite_s: int = field(default_factory=lambda: int(os.environ.get("VENTANA_LIMITE_S", "60")))
    max_caracteres: int = field(default_factory=lambda: int(os.environ.get("MAX_CARACTERES", "1000")))

    datos_dir: Path = field(default_factory=lambda: Path(os.environ.get("DATOS_DIR", str(RAIZ_REPO / "src" / "data"))))
    registros_dir: Path = field(default_factory=lambda: Path(os.environ.get("REGISTROS_DIR", str(RAIZ_REPO / "registros"))))
    monitoreo_gpu: bool = field(default_factory=lambda: _bool("MONITOREO_GPU", True))

    @property
    def usa_modelo(self) -> bool:
        return self.modo_modelo == "vllm"


def cargar_config() -> Configuracion:
    """Crea una configuración nueva a partir del entorno actual (las pruebas la recrean)."""
    return Configuracion()


CONFIG = cargar_config()
