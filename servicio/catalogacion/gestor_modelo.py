"""Gestor de inactividad del modelo: lo baja de la GPU sin chat y lo sube cuando llega una consulta.

Qué hace:
  - Cada mensaje del chat cuenta como actividad (registrar_actividad). Si el modelo estaba abajo,
    empieza a subirlo de inmediato, en segundo plano, aunque esa consulta se resuelva solo con reglas.
  - Un hilo revisa cada pocos segundos: si pasaron `inactividad_s` (10 min por omisión) desde la
    última actividad y no hay llamadas al modelo en curso, lo baja.
  - Antes de cada llamada al modelo, el cliente pide reservar(): si el modelo está abajo o subiendo,
    espera a que termine de subir (unos 7 s en nivel 2) y cuenta la llamada como «en curso» para que nadie lo
    baje a la mitad. liberar() la cierra y renueva la actividad.
  - «Bajar» usa el modo suspensión de vLLM (nivel 2 por omisión): se borran los pesos y la caché KV,
    así la VRAM vuelve casi a reposo sin ocupar RAM. «Subir» relee los pesos del disco local (el
    cliente decide el nivel; ver cliente_modelo.py). No hay descarga ni conexión externa: todo ocurre
    dentro del contenedor vllm.
  - Guarda cada cambio (bajado, subido, errores) en registros/eventos_modelo.jsonl con la VRAM medida.
Recibe: un cliente con dormir(), despertar() y esta_dormido(); el tiempo de inactividad.
Devuelve: estado() para la API y la página de monitoreo.
Se relaciona con cliente_modelo.py (reservar/liberar), api/app.py y monitoreo.py.
"""
from __future__ import annotations

import json
import threading
import time
from collections import deque
from pathlib import Path
from typing import Callable

ACTIVO, DORMIDO, SUBIENDO, BAJANDO, DESCONOCIDO = "activo", "dormido", "subiendo", "bajando", "desconocido"


class GestorModelo:
    def __init__(self, cliente, inactividad_s: float = 600, intervalo_s: float = 5.0,
                 reloj: Callable[[], float] = time.time, ruta_eventos: Path | None = None,
                 lectura_gpu: Callable[[], dict | None] | None = None) -> None:
        self.cliente = cliente
        self.inactividad_s = float(inactividad_s)
        self.intervalo_s = intervalo_s
        self.reloj = reloj
        self.ruta_eventos = ruta_eventos
        self.lectura_gpu = lectura_gpu
        self.condicion = threading.Condition()
        self.estado_actual = DESCONOCIDO
        self.ultima_actividad = reloj()
        self.en_curso = 0
        self.eventos: deque = deque(maxlen=100)
        self.ultimo_error: str | None = None
        self._hilo: threading.Thread | None = None
        self._detener = threading.Event()

    # ------------------------------------------------------------------ estado real del servidor
    def sincronizar(self) -> str:
        """Lee /is_sleeping. Solo corrige el estado cuando no hay una transición en marcha."""
        try:
            dormido = self.cliente.esta_dormido()
        except Exception as error:  # noqa: BLE001 - servidor apagado o arrancando
            with self.condicion:
                if self.estado_actual not in (SUBIENDO, BAJANDO):
                    self.estado_actual = DESCONOCIDO
                    self.ultimo_error = f"sin respuesta del servidor del modelo ({error.__class__.__name__})"
                self.condicion.notify_all()
                return self.estado_actual
        with self.condicion:
            if self.estado_actual not in (SUBIENDO, BAJANDO):
                anterior = self.estado_actual
                self.estado_actual = DORMIDO if dormido else ACTIVO
                if anterior == DESCONOCIDO and self.estado_actual == ACTIVO:
                    # El servidor acaba de aparecer (o la API arrancó): cuenta desde ahora.
                    self.ultima_actividad = self.reloj()
                self.ultimo_error = None
            self.condicion.notify_all()
            return self.estado_actual

    # ------------------------------------------------------------------ actividad del chat
    def registrar_actividad(self) -> None:
        """Llamado en cada mensaje del chat: renueva los 10 min y, si hace falta, sube el modelo."""
        with self.condicion:
            self.ultima_actividad = self.reloj()
            if self.estado_actual == DORMIDO:
                self._lanzar_subida()

    def reservar(self, timeout: float) -> tuple[bool, float]:
        """Espera a que el modelo esté arriba y marca una llamada en curso. Devuelve (listo, espera_s)."""
        inicio = time.perf_counter()
        fin = inicio + timeout
        with self.condicion:
            while True:
                if self.estado_actual in (ACTIVO, DESCONOCIDO):
                    # DESCONOCIDO: se deja pasar y el cliente informará el error real de conexión.
                    self.en_curso += 1
                    self.ultima_actividad = self.reloj()
                    return True, round(time.perf_counter() - inicio, 3)
                if self.estado_actual == DORMIDO:
                    self._lanzar_subida()
                restante = fin - time.perf_counter()
                if restante <= 0:
                    return False, round(time.perf_counter() - inicio, 3)
                self.condicion.wait(restante)

    def liberar(self) -> None:
        with self.condicion:
            self.en_curso = max(0, self.en_curso - 1)
            self.ultima_actividad = self.reloj()
            self.condicion.notify_all()

    # ------------------------------------------------------------------ bajar y subir
    def revisar(self) -> None:
        """Una vuelta del vigilante: baja el modelo si lleva `inactividad_s` sin actividad."""
        if self.inactividad_s <= 0:
            return
        with self.condicion:
            estado = self.estado_actual
            inactivo = self.reloj() - self.ultima_actividad
            bajar = estado == ACTIVO and self.en_curso == 0 and inactivo >= self.inactividad_s
            if bajar:
                self.estado_actual = BAJANDO
                marca = self.reloj()
        if estado in (SUBIENDO, BAJANDO):
            return
        if not bajar:
            self.sincronizar()  # concilia con el estado real del servidor (por si se reinició)
            return
        vram_antes = self._vram()
        inicio = time.perf_counter()
        try:
            self.cliente.dormir()
        except Exception as error:  # noqa: BLE001
            with self.condicion:
                self.estado_actual = DESCONOCIDO
                self.ultimo_error = f"no se pudo bajar el modelo: {error}"[:200]
                self.condicion.notify_all()
            self._evento("error_al_bajar", {"error": self.ultimo_error})
            return
        duracion = round(time.perf_counter() - inicio, 2)
        with self.condicion:
            self.estado_actual = DORMIDO
            self._evento("bajado", {"motivo": f"{inactivo:.0f} s sin actividad del chat", "duracion_s": duracion,
                                    "vram_antes_mib": vram_antes}, medir_vram_despues=True)
            # Si llegó un mensaje mientras bajaba, se vuelve a subir de inmediato.
            if self.ultima_actividad > marca:
                self._lanzar_subida()
            self.condicion.notify_all()

    def _lanzar_subida(self) -> None:
        """Requiere el candado. Arranca la subida en un hilo para no bloquear la consulta actual."""
        if self.estado_actual != DORMIDO:
            return
        self.estado_actual = SUBIENDO
        threading.Thread(target=self._subir, name="subir-modelo", daemon=True).start()

    def _subir(self) -> None:
        vram_antes = self._vram()
        inicio = time.perf_counter()
        try:
            self.cliente.despertar()
        except Exception as error:  # noqa: BLE001
            with self.condicion:
                self.estado_actual = DORMIDO
                self.ultimo_error = f"no se pudo subir el modelo: {error}"[:200]
                self.condicion.notify_all()
            self._evento("error_al_subir", {"error": self.ultimo_error})
            return
        duracion = round(time.perf_counter() - inicio, 2)
        with self.condicion:
            self.estado_actual = ACTIVO
            self.ultima_actividad = self.reloj()
            self.ultimo_error = None
            self._evento("subido", {"motivo": "actividad del chat", "duracion_s": duracion,
                                    "vram_antes_mib": vram_antes}, medir_vram_despues=True)
            self.condicion.notify_all()

    # ------------------------------------------------------------------ vigilante
    def iniciar(self) -> None:
        if self._hilo is not None or self.inactividad_s <= 0:
            return
        self.sincronizar()
        self._hilo = threading.Thread(target=self._ciclo, name="vigilante-modelo", daemon=True)
        self._hilo.start()

    def detener(self) -> None:
        self._detener.set()

    def _ciclo(self) -> None:
        while not self._detener.wait(self.intervalo_s):
            try:
                self.revisar()
            except Exception as error:  # noqa: BLE001 - el vigilante no debe morir
                self.ultimo_error = f"vigilante: {error}"[:200]

    # ------------------------------------------------------------------ consulta
    def estado(self) -> dict:
        with self.condicion:
            inactivo = max(0.0, self.reloj() - self.ultima_actividad)
            para_bajar = None
            if self.estado_actual == ACTIVO and self.inactividad_s > 0 and not self.en_curso:
                para_bajar = max(0.0, self.inactividad_s - inactivo)
            return {"estado": self.estado_actual, "inactividad_s": self.inactividad_s,
                    "segundos_sin_actividad": round(inactivo, 1),
                    "segundos_para_bajar": None if para_bajar is None else round(para_bajar, 1),
                    "llamadas_en_curso": self.en_curso, "ultimo_error": self.ultimo_error,
                    "eventos": list(self.eventos)[-20:]}

    def _vram(self) -> int | None:
        lectura = self.lectura_gpu() if self.lectura_gpu else None
        return lectura.get("vram_mib") if lectura else None

    def _evento(self, evento: str, detalle: dict, medir_vram_despues: bool = False) -> None:
        """Se llama con el candado tomado, así los eventos quedan en el orden real de los cambios.

        La VRAM «después» se lee en otro hilo un poco más tarde (el muestreador lee nvidia-smi cada
        segundo), para no frenar a las consultas que esperan el modelo.
        """
        registro = {"t": self.reloj(), "evento": evento, **detalle}
        self.eventos.append(registro)

        def completar() -> None:
            if medir_vram_despues and self.lectura_gpu:
                time.sleep(1.5)
                registro["vram_despues_mib"] = self._vram()
            self._guardar(registro)

        if medir_vram_despues and self.lectura_gpu:
            threading.Thread(target=completar, name="evento-modelo", daemon=True).start()
        else:
            completar()

    def _guardar(self, registro: dict) -> None:
        if self.ruta_eventos is None:
            return
        try:
            self.ruta_eventos.parent.mkdir(parents=True, exist_ok=True)
            with self.ruta_eventos.open("a", encoding="utf-8") as archivo:
                archivo.write(json.dumps(registro, ensure_ascii=False) + "\n")
        except OSError:
            pass
