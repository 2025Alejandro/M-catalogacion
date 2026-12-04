"""Monitoreo del modelo local: tokens, VRAM, GPU y estado del servidor (plan, sección 6).

Qué hace:
  - MuestreadorGPU lee la GPU cada segundo con nvidia-smi (herramienta de NVIDIA) y guarda una
    ventana de una hora de utilización y VRAM.
  - RegistroConsultas guarda cada consulta del chat (modelo, ruta, tokens, latencia) con sus marcas de
    inicio y fin, y calcula VRAM antes, pico de VRAM y pico de utilización cruzando esas marcas con
    las muestras. También guarda los incidentes (IDs o timecodes inventados, tiempos agotados).
  - leer_metricas_vllm interpreta las métricas Prometheus de vLLM.
  - verificacion_local arma la lista de la sección 6.3 («Ejecución 100 % local»).
Recibe: nada al crearse; luego, marcas de consultas.
Devuelve: diccionarios listos para JSON.
Se relaciona con api/app.py (endpoints /api/monitoreo/*) y agente.py.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import time
from collections import deque
from pathlib import Path
from urllib.parse import urlparse

from .config import CONFIG

METRICAS_VLLM = [
    "vllm:prompt_tokens_total", "vllm:generation_tokens_total", "vllm:kv_cache_usage_perc",
    "vllm:gpu_cache_usage_perc", "vllm:num_requests_running", "vllm:num_requests_waiting",
    "vllm:time_to_first_token_seconds", "vllm:e2e_request_latency_seconds",
]
CLAVES_EXTERNAS = ["OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GOOGLE_API_KEY", "GEMINI_API_KEY",
                   "AZURE_OPENAI_API_KEY", "MISTRAL_API_KEY", "COHERE_API_KEY", "GROQ_API_KEY",
                   "TOGETHER_API_KEY", "HF_TOKEN", "HUGGING_FACE_HUB_TOKEN"]


class MuestreadorGPU:
    def __init__(self, intervalo_s: float = 1.0, capacidad: int = 3600) -> None:
        self.intervalo = intervalo_s
        self.muestras: deque = deque(maxlen=capacidad)
        self.disponible = bool(shutil.which("nvidia-smi"))
        self.nombre = ""
        self._hilo: threading.Thread | None = None
        self._candado = threading.Lock()
        self.error = "" if self.disponible else "nvidia-smi no está disponible en este contenedor"

    def leer(self) -> dict | None:
        if not self.disponible:
            return None
        try:
            salida = subprocess.run(
                ["nvidia-smi", "--query-gpu=name,utilization.gpu,memory.used,memory.total",
                 "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=5, check=True,
            ).stdout.strip().splitlines()[0]
            nombre, util, usada, total = [parte.strip() for parte in salida.split(",")]
            self.nombre = nombre
            return {"t": round(time.time(), 2), "util": float(util), "vram_mib": float(usada), "vram_total_mib": float(total)}
        except (subprocess.SubprocessError, ValueError, IndexError, OSError) as error:
            self.error = str(error)
            return None

    def registrar(self) -> dict | None:
        muestra = self.leer()
        if muestra:
            with self._candado:
                self.muestras.append(muestra)
        return muestra

    def _bucle(self) -> None:
        while True:
            self.registrar()
            time.sleep(self.intervalo)

    def iniciar(self) -> None:
        if self.disponible and self._hilo is None:
            self._hilo = threading.Thread(target=self._bucle, name="muestreador-gpu", daemon=True)
            self._hilo.start()

    def ventana(self, desde: float | None = None, hasta: float | None = None) -> list[dict]:
        with self._candado:
            datos = list(self.muestras)
        return [m for m in datos if (desde is None or m["t"] >= desde) and (hasta is None or m["t"] <= hasta)]

    def ultima(self) -> dict | None:
        with self._candado:
            return self.muestras[-1] if self.muestras else None


class RegistroConsultas:
    def __init__(self, gpu: MuestreadorGPU, carpeta: Path | None = None, capacidad: int = 500) -> None:
        self.gpu = gpu
        self.consultas: deque = deque(maxlen=capacidad)
        self.incidentes: deque = deque(maxlen=capacidad)
        self.carpeta = carpeta or CONFIG.registros_dir
        self._candado = threading.Lock()

    def _anexar(self, archivo: str, registro: dict) -> None:
        try:
            self.carpeta.mkdir(parents=True, exist_ok=True)
            with open(self.carpeta / archivo, "a", encoding="utf-8") as f:
                f.write(json.dumps(registro, ensure_ascii=False) + "\n")
        except OSError:
            pass

    def iniciar_consulta(self) -> dict:
        # Muestra síncrona: las consultas cortas pueden durar menos que el periodo del muestreador.
        antes = self.gpu.registrar() or self.gpu.ultima()
        return {"inicio": time.time(), "vram_antes_mib": antes["vram_mib"] if antes else None}

    def cerrar_consulta(self, marca: dict, datos: dict) -> dict:
        self.gpu.registrar()
        fin = time.time()
        ventana = self.gpu.ventana(marca["inicio"] - 0.5, fin + 0.5)
        registro = {
            "id": f"c{int(marca['inicio'] * 1000)}",
            "inicio": round(marca["inicio"], 3),
            "fin": round(fin, 3),
            "latencia_total_s": round(fin - marca["inicio"], 3),
            "vram_antes_mib": marca["vram_antes_mib"],
            "vram_pico_mib": max((m["vram_mib"] for m in ventana), default=None),
            "util_pico": max((m["util"] for m in ventana), default=None),
            **datos,
        }
        with self._candado:
            self.consultas.append(registro)
        self._anexar("consultas.jsonl", registro)
        return registro

    def actualizar_picos(self, registro: dict) -> dict:
        """Recalcula los picos con las muestras que llegaron después del cierre (hasta +1.5 s)."""
        ventana = self.gpu.ventana(registro["inicio"] - 0.5, registro["fin"] + 1.5)
        if ventana:
            registro["vram_pico_mib"] = max(m["vram_mib"] for m in ventana)
            registro["util_pico"] = max(m["util"] for m in ventana)
        return registro

    def incidente(self, tipo: str, detalle: dict) -> None:
        registro = {"t": round(time.time(), 3), "tipo": tipo, **detalle}
        with self._candado:
            self.incidentes.append(registro)
        self._anexar("incidentes.jsonl", registro)

    def lista(self, n: int = 50) -> list[dict]:
        with self._candado:
            return [self.actualizar_picos(dict(c)) for c in list(self.consultas)[-n:]]

    def lista_incidentes(self, n: int = 50) -> list[dict]:
        with self._candado:
            return list(self.incidentes)[-n:]


def leer_metricas_vllm(texto: str) -> dict:
    """Suma contadores e histogramas (_sum/_count) de las métricas de interés."""
    valores: dict[str, float] = {}
    for linea in texto.splitlines():
        if not linea or linea.startswith("#"):
            continue
        try:
            nombre_etiquetas, valor = linea.rsplit(" ", 1)
            nombre = nombre_etiquetas.split("{", 1)[0]
            valores[nombre] = valores.get(nombre, 0.0) + float(valor)
        except ValueError:
            continue
    resultado = {"disponibles": sorted(n for n in METRICAS_VLLM if n in valores or f"{n}_count" in valores)}
    for nombre in METRICAS_VLLM:
        if nombre in valores:
            resultado[nombre] = valores[nombre]
        elif f"{nombre}_count" in valores:
            cuenta = valores[f"{nombre}_count"]
            resultado[nombre] = {"cuenta": cuenta, "suma": valores.get(f"{nombre}_sum", 0.0),
                                 "promedio": (valores.get(f"{nombre}_sum", 0.0) / cuenta) if cuenta else None}
    return resultado


def sin_ruta_a_internet(ruta_tabla: Path = Path("/proc/net/route")) -> bool | None:
    """True si el contenedor no tiene ruta por defecto, es decir, no puede salir del equipo.

    Se comprueba leyendo la tabla de rutas del propio contenedor: no se intenta ninguna conexión.
    Devuelve None fuera de Linux (por ejemplo, al correr las pruebas en Windows).
    """
    try:
        lineas = ruta_tabla.read_text().splitlines()[1:]
    except OSError:
        return None
    return not any(partes[1] == "00000000" for partes in (l.split() for l in lineas) if len(partes) > 1)


def verificacion_local(config=CONFIG) -> dict:
    """Lista de la sección 6.3. Lo que no se puede comprobar desde aquí se lee de las evidencias."""
    host = urlparse(config.vllm_url_base).hostname or ""
    externas = [c for c in CLAVES_EXTERNAS if os.environ.get(c)]
    prueba_desconexion = None
    archivo = config.registros_dir / "prueba_desconexion.json"
    if archivo.exists():
        try:
            prueba_desconexion = json.loads(archivo.read_text(encoding="utf-8"))
        except ValueError:
            prueba_desconexion = None
    return {
        "servidor_modelo": config.vllm_url_base,
        "servidor_privado": host in {"127.0.0.1", "localhost", "vllm"},
        "api_sin_ruta_a_internet": sin_ruta_a_internet(),
        "claves_externas_encontradas": externas,
        "sin_claves_externas": not externas,
        "modelo_sin_conexion": config.vllm_sin_conexion,
        "prueba_desconexion": prueba_desconexion,
        "nota": ("La interfaz Streamlit solo dibuja pantallas: el texto de las preguntas lo procesa el "
                 "modelo local, que recibe las peticiones a través de la API Flask."),
    }
