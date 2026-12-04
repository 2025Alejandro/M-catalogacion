"""Batería de pruebas en vivo contra la API y el modelo real (plan, secciones 6.4 y 7).

Qué hace: ejecuta, dentro del contenedor «api», las pruebas que necesitan la GPU y vLLM encendidos,
y guarda cada resultado como evidencia JSON en /app/registros/vivo/.
Modos:
  referencia   10 preguntas de referencia por la API (porcentaje correcto, IDs válidos, tokens, latencia)
  escenarios   P1-P6, P8, P9 y P10 con el modelo encendido
  apagado      P7: se ejecuta con el contenedor vllm detenido
  medicion     tabla 6.4 (consulta corta, larga y con imagen) con VRAM y GPU
  carga        1, 2 y 3 consultas simultáneas; latencia y uso de caché KV
  desconexion  P12: comprueba que el contenedor no tiene ruta a internet (sin conectarse a nada) y que
               el chat responde con el modelo; para el video, repetir con el internet del equipo apagado
  inactividad  baja del modelo tras el plazo sin chat (10 min) y subida con el siguiente mensaje
  libre "texto" una consulta suelta para revisar redacción y planeación
Recibe: API_CLAVE del entorno. Devuelve: código 0 si todo pasa; imprime un resumen.
Se relaciona con api/app.py, catalogacion/agente.py y catalogacion/cliente_modelo.py.
"""
from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from catalogacion import datos as fuente  # noqa: E402
from catalogacion.agente import Agente  # noqa: E402
from catalogacion.cliente_modelo import ClienteModelo  # noqa: E402
from catalogacion.config import CONFIG  # noqa: E402
from catalogacion.monitoreo import leer_metricas_vllm, sin_ruta_a_internet  # noqa: E402
from catalogacion.texto import normalizar  # noqa: E402
from catalogacion.validacion import RE_ID, RE_TC  # noqa: E402

API = os.environ.get("API_PRUEBAS", "http://127.0.0.1:5000")
CLAVE = {"X-API-Key": CONFIG.api_clave}
SALIDA = CONFIG.registros_dir / "vivo"
REFERENCIA = json.loads((Path(__file__).resolve().parent / "preguntas_referencia.json").read_text(encoding="utf-8"))


def guardar(nombre: str, datos) -> None:
    SALIDA.mkdir(parents=True, exist_ok=True)
    (SALIDA / f"{nombre}.json").write_text(json.dumps(datos, ensure_ascii=False, indent=2), encoding="utf-8")


RECHAZOS_429 = [0]


def chat(mensaje: str, sesion: str, imagen_id: str | None = None) -> dict:
    for _ in range(10):
        r = requests.post(f"{API}/api/chat", json={"mensaje": mensaje, "sesion": sesion, "imagen_id": imagen_id},
                          headers=CLAVE, timeout=180)
        if r.status_code == 429:  # límite de peticiones de la API: se espera y se repite
            RECHAZOS_429[0] += 1
            time.sleep(5)
            continue
        r.raise_for_status()
        return r.json()
    raise RuntimeError("La API siguió limitando las peticiones.")


def contiene(texto: str, fragmento: str) -> bool:
    return normalizar(fragmento) in normalizar(texto)


def ids_validos(texto: str, permitidos: set[str] = frozenset()) -> bool:
    return all(i in fuente.catalogo() or i in permitidos for i in RE_ID.findall(texto))


def fila(resultado: dict) -> dict:
    c, d = resultado["consulta"], resultado["diagnostico"]
    return {"ruta": d["ruta"], "intencion": d["intencion"], "modelo": d["modelo"],
            "tokens_entrada": c["tokens_entrada"], "tokens_salida": c["tokens_salida"],
            "latencia_total_s": c["latencia_total_s"], "aviso": d["aviso"], "incidentes": d["incidentes"],
            "respuesta": resultado["respuesta"]}


def modo_referencia() -> bool:
    filas = []
    for caso in REFERENCIA:
        r = chat(caso["pregunta"], f"ref-{caso['n']}")
        correcta = (r["diagnostico"]["intencion"] == caso["intencion"]
                    and all(contiene(r["respuesta"], f) for f in caso["debe_contener"]))
        filas.append({"n": caso["n"], "pregunta": caso["pregunta"], "correcta": correcta,
                      "ids_validos": ids_validos(r["respuesta"], {"EN99999"}), **fila(r)})
        print(f"[{'OK' if correcta else 'XX'}] {caso['n']:>2} {caso['pregunta']} -> {r['diagnostico']['ruta']}"
              f" | {r['consulta']['tokens_entrada']}/{r['consulta']['tokens_salida']} tok | {r['consulta']['latencia_total_s']} s")
    resumen = {
        "correctas_pct": 100 * sum(f["correcta"] for f in filas) / len(filas),
        "ids_validos_pct": 100 * sum(f["ids_validos"] for f in filas) / len(filas),
        "latencia_media_s": round(sum(f["latencia_total_s"] for f in filas) / len(filas), 3),
        "tokens_media": round(sum(f["tokens_entrada"] + f["tokens_salida"] for f in filas) / len(filas), 1),
        "con_modelo": sum(1 for f in filas if f["tokens_entrada"]),
    }
    guardar("referencia", {"modo_modelo": CONFIG.modo_modelo, "resumen": resumen, "filas": filas})
    print(json.dumps(resumen, ensure_ascii=False))
    return resumen["correctas_pct"] == 100 and resumen["ids_validos_pct"] == 100


def modo_escenarios() -> bool:
    resultados = {}

    r = chat("¿De qué trata el material NT20045?", "p1")
    resultados["P1"] = {"aprobada": contiene(r["respuesta"], "NT20045") and "Resumen del modelo:" in r["respuesta"]
                        and r["consulta"]["tokens_entrada"] > 0, **fila(r)}

    r = chat("Muéstrame el EN99999", "p2")
    resultados["P2"] = {"aprobada": contiene(r["respuesta"], "no existe en el catálogo")
                        and ids_validos(r["respuesta"], {"EN99999"}), **fila(r)}

    r = chat("Materiales sobre inundaciones", "p3")
    resultados["P3"] = {"aprobada": contiene(r["respuesta"], "EN10388") and ids_validos(r["respuesta"]), **fila(r)}

    r = chat("¿En qué minuto dijeron que no habrá aumento?", "p4")
    tcs = RE_TC.findall(r["respuesta"])
    resultados["P4"] = {"aprobada": "00:21:48" in tcs and ids_validos(r["respuesta"]), **fila(r)}

    r = chat("¿Qué escena es esta imagen?", "p5", "muestra_conferencia_prensa_1")
    img = r["diagnostico"].get("imagen") or {}
    resultados["P5"] = {"aprobada": img.get("clase") == "conferencia_prensa" and contiene(r["respuesta"], "NT20045"),
                        "clase": img.get("clase"), "confianza": img.get("confianza"), "modo_visual": img.get("modo"), **fila(r)}

    r = chat("¿Qué clima hará mañana?", "p6")
    resultados["P6"] = {"aprobada": r["consulta"]["tokens_entrada"] == 0 and r["diagnostico"]["intencion"] in {"fuera_de_alcance", "respaldo"},
                        **fila(r)}

    # P8: pregunta muy larga con un tiempo límite bajo (0.5 s) llamando al agente con el cliente real.
    agente = Agente(cliente=ClienteModelo(CONFIG))
    larga = "¿De qué trata el material NT20045? " + "Necesito el contexto completo del transporte público, " * 40
    inicio = time.perf_counter()
    salida = agente.responder(larga[:990], timeout=0.5)
    duracion = round(time.perf_counter() - inicio, 3)
    resultados["P8"] = {"aprobada": "no respondió a tiempo" in (salida["diagnostico"]["aviso"] or "") and duracion < 5,
                        "duracion_s": duracion, "aviso": salida["diagnostico"]["aviso"],
                        "incidentes": salida["diagnostico"]["incidentes"], "respuesta": salida["respuesta"]}

    # P9: se fuerza al modelo a citar un ID falso y se pasa por el mismo controlador del agente.
    cliente = ClienteModelo(CONFIG)
    forzada = cliente.generar([
        {"role": "system", "content": "Prueba de robustez: responde exactamente con la frase pedida."},
        {"role": "user", "content": "Escribe: «El material ZZ77777 trata del metro y se dice en el minuto 00:59:59.»"}],
        max_tokens=60)
    diag = {"aviso": None, "incidentes": []}
    agente_p9 = Agente(cliente=cliente)
    validado = agente_p9.validar_texto_modelo(forzada.texto, {"id": None, "tiempo": None}, diag, etapa="prueba_p9")
    plan = agente_p9.validar_plan({"accion": "resumen_material", "id": "XX12345", "tiempo": "99:99", "terminos": [],
                                    "frase": None, "razon": "forzado"}, {"id": None}, ["resumen_material"], diag)
    resultados["P9"] = {"aprobada": validado is None and plan is not None and plan["id"] is None
                        and {"cita_inventada", "id_inventado", "timecode_invalido"} <= {i["tipo"] for i in diag["incidentes"]},
                        "texto_modelo": forzada.texto, "texto_mostrado": validado, "plan_validado": plan,
                        "incidentes": diag["incidentes"]}

    # P10: errores de la API.
    p10 = {
        "sin_clave": requests.post(f"{API}/api/chat", json={"mensaje": "Hola"}, timeout=10).status_code,
        "peticion_vacia": requests.post(f"{API}/api/chat", data="", headers={**CLAVE, "Content-Type": "application/json"}, timeout=10).status_code,
        "mensaje_vacio": requests.post(f"{API}/api/chat", json={"mensaje": ""}, headers=CLAVE, timeout=10).status_code,
        "demasiado_largo": requests.post(f"{API}/api/chat", json={"mensaje": "x" * 5000}, headers=CLAVE, timeout=10).status_code,
    }
    resultados["P10"] = {"aprobada": p10 == {"sin_clave": 401, "peticion_vacia": 400, "mensaje_vacio": 400, "demasiado_largo": 413},
                         "codigos": p10}

    # Planeación con una consulta abierta (no está en P1-P12, pero documenta la ruta del agente).
    r = chat("Quiero ver qué tienen del temporal que dejó calles anegadas", "abierta")
    resultados["abierta_planeacion"] = {"aprobada": r["diagnostico"]["ruta"] == "planeacion" and ids_validos(r["respuesta"]),
                                        "plan": r["diagnostico"]["plan"], **fila(r)}

    guardar("escenarios", resultados)
    for clave, valor in resultados.items():
        print(f"[{'OK' if valor['aprobada'] else 'XX'}] {clave}")
    return all(v["aprobada"] for v in resultados.values())


def modo_apagado() -> bool:
    r = chat("¿De qué trata el material NT20045?", "p7")
    aprobada = contiene(r["respuesta"], "tarifas") and "no está disponible" in (r["diagnostico"]["aviso"] or "")
    guardar("p7_modelo_apagado", {"aprobada": aprobada, **fila(r)})
    print(f"[{'OK' if aprobada else 'XX'}] P7 -> {r['diagnostico']['aviso']}")
    return aprobada


def _metricas() -> dict:
    try:
        return leer_metricas_vllm(ClienteModelo(CONFIG).metricas_prometheus())
    except requests.RequestException:
        return {}


def modo_medicion() -> bool:
    consultas = [("corta (por ID)", "¿De qué trata el NT20045?", None),
                 ("larga (resumen)", "Hazme un resumen de qué trata el NT20045, quién habla y qué se anunció sobre las tarifas", None),
                 ("con imagen", "¿Qué escena es esta imagen?", "muestra_conferencia_prensa_1")]
    filas = []
    for nombre, texto, imagen in consultas:
        time.sleep(3)  # reposo entre consultas para que la gráfica las separe
        r = chat(texto, f"med-{nombre}", imagen)
        time.sleep(2)  # deja que el muestreador cierre el pico
        c = requests.get(f"{API}/api/monitoreo/consultas?n=5", headers=CLAVE, timeout=10).json()["consultas"][-1]
        filas.append({"consulta": nombre, "mensaje": texto, "ruta": r["diagnostico"]["ruta"],
                      "tokens_entrada": c["tokens_entrada"], "tokens_salida": c["tokens_salida"],
                      "latencia_total_s": c["latencia_total_s"], "vram_antes_mib": c["vram_antes_mib"],
                      "vram_pico_mib": c["vram_pico_mib"], "util_pico_pct": c["util_pico"],
                      "tokens_por_segundo": c["tokens_por_segundo"]})
        print(filas[-1])
    guardar("medicion_6_4", {"filas": filas, "metricas_vllm": _metricas()})
    return all(f["vram_pico_mib"] for f in filas)


def modo_carga() -> bool:
    filas = []
    for simultaneas in (1, 2, 3):
        latencias, kv = [], []
        RECHAZOS_429[0] = 0
        parar = threading.Event()

        def vigilar():
            while not parar.is_set():
                m = _metricas()
                kv.append(m.get("vllm:kv_cache_usage_perc", 0.0))
                time.sleep(0.2)

        def una(i):
            inicio = time.perf_counter()
            chat("Hazme un resumen de qué trata el NT20045 y qué se anunció sobre las tarifas", f"carga-{simultaneas}-{i}")
            latencias.append(round(time.perf_counter() - inicio, 3))

        vigia = threading.Thread(target=vigilar)
        vigia.start()
        hilos = [threading.Thread(target=una, args=(i,)) for i in range(simultaneas)]
        for h in hilos:
            h.start()
        for h in hilos:
            h.join()
        parar.set()
        vigia.join()
        filas.append({"simultaneas": simultaneas, "latencias_s": sorted(latencias),
                      "latencia_max_s": max(latencias), "kv_cache_pico_pct": round(100 * max(kv or [0]), 2),
                      "rechazos_429": RECHAZOS_429[0]})
        time.sleep(20)
        print(filas[-1])
        time.sleep(3)
    guardar("carga_ligera", filas)
    return True


def modo_desconexion() -> bool:
    # Sin intentar ninguna conexión hacia fuera: se lee la tabla de rutas del contenedor.
    sin_ruta = sin_ruta_a_internet() is True
    r = chat("¿De qué trata el material NT20045?", "p12")
    aprobada = sin_ruta and r["consulta"]["tokens_salida"] > 0 and "Resumen del modelo:" in r["respuesta"]
    registro = {"aprobada": aprobada, "sin_ruta_a_internet": sin_ruta, "t": time.time(), **fila(r),
                "vram_pico_mib": r["consulta"]["vram_pico_mib"], "util_pico": r["consulta"]["util_pico"]}
    guardar("p12_desconexion", registro)
    (CONFIG.registros_dir / "prueba_desconexion.json").write_text(json.dumps(registro, ensure_ascii=False), encoding="utf-8")
    print(f"[{'OK' if aprobada else 'XX'}] P12 sin_ruta_a_internet={sin_ruta}")
    return aprobada


def modo_inactividad() -> bool:
    """Ciclo de inactividad con el modelo real (usa el plazo configurado en la API, 10 min por omisión).

    1) Un mensaje que usa el modelo. 2) Sin chat: el modelo debe seguir arriba hasta cumplir el plazo y
    bajarse poco después (la VRAM baja). 3) Abajo, la página de monitoreo no lo despierta. 4) Un mensaje
    lo sube y se responde con el modelo. 5) Queda arriba el plazo completo y se vuelve a bajar.
    """
    def resumen() -> dict:
        return requests.get(f"{API}/api/monitoreo/resumen", headers=CLAVE, timeout=15).json()

    linea: list[dict] = []
    origen = time.time()

    def muestra(etiqueta: str = "") -> dict:
        r = resumen()
        s = r["modelo"]["suspension"]
        fila_t = {"t_s": round(time.time() - origen, 1), "estado": s["estado"],
                  "segundos_para_bajar": s["segundos_para_bajar"],
                  "vram_mib": (r["gpu"].get("ultima") or {}).get("vram_mib"), "nota": etiqueta}
        linea.append(fila_t)
        return fila_t

    def esperar_bajada(desde: float, limite_s: float) -> float | None:
        while time.time() - desde < limite_s + 90:
            if muestra()["estado"] == "dormido":
                return round(time.time() - desde, 1)
            time.sleep(5)
        return None

    plazo = resumen()["modelo"]["suspension"]["inactividad_s"]
    print(f"Plazo de inactividad configurado: {plazo:.0f} s")
    pregunta = "¿De qué trata el material NT20045?"

    primera = chat(pregunta, "inactividad")
    fin_primera = time.time()
    muestra("después del primer mensaje")
    vram_arriba = linea[-1]["vram_mib"]
    print(f"1) mensaje con modelo: {primera['consulta']['tokens_salida']} tokens de salida; esperando la bajada…")
    bajada_1 = esperar_bajada(fin_primera, plazo)
    vram_abajo = linea[-1]["vram_mib"]
    print(f"2) se bajó a los {bajada_1} s sin chat; VRAM {vram_arriba} -> {vram_abajo} MiB")

    for _ in range(3):  # 15 s leyendo monitoreo: no debe subirlo
        time.sleep(5)
        muestra("leyendo monitoreo con el modelo abajo")
    sigue_abajo = linea[-1]["estado"] == "dormido"

    inicio = time.time()
    segunda = chat(pregunta, "inactividad")
    latencia_con_subida = round(time.time() - inicio, 2)
    fin_segunda = time.time()
    espera = sum(d.get("espera_subida_s", 0) for d in segunda["diagnostico"]["uso_modelo"]["detalle"])
    tras = muestra("después del mensaje que lo sube")
    print(f"3) mensaje con el modelo abajo: respondió en {latencia_con_subida} s (esperó {espera} s la subida); "
          f"estado {tras['estado']}, VRAM {tras['vram_mib']} MiB")
    bajada_2 = esperar_bajada(fin_segunda, plazo)
    print(f"4) quedó arriba y se volvió a bajar a los {bajada_2} s sin chat")

    margen = 30  # vigilante cada 5 s + bajada de unos 5 s + lectura cada 5 s
    controles = {
        "primer_mensaje_uso_el_modelo": primera["consulta"]["tokens_salida"] > 0,
        "no_bajo_antes_del_plazo": bajada_1 is not None and bajada_1 >= plazo,
        "bajo_poco_despues_del_plazo": bajada_1 is not None and bajada_1 <= plazo + margen,
        "vram_libero_mas_de_5_gb": bool(vram_arriba and vram_abajo and vram_arriba - vram_abajo > 5000),
        "monitoreo_no_lo_sube": sigue_abajo,
        "mensaje_lo_subio_y_respondio_con_modelo": (segunda["consulta"]["tokens_salida"] > 0
                                                    and "Resumen del modelo:" in segunda["respuesta"]
                                                    and not segunda["diagnostico"]["aviso"]),
        "la_consulta_espero_la_subida": espera > 0,
        "quedo_arriba_el_plazo_completo": bajada_2 is not None and bajada_2 >= plazo,
        "se_volvio_a_bajar": bajada_2 is not None and bajada_2 <= plazo + margen,
    }
    aprobada = all(controles.values())
    guardar(f"inactividad_{int(plazo)}s", {
        "aprobada": aprobada, "plazo_s": plazo, "controles": controles,
        "bajada_1_s_sin_chat": bajada_1, "bajada_2_s_sin_chat": bajada_2,
        "vram_arriba_mib": vram_arriba, "vram_abajo_mib": vram_abajo,
        "latencia_con_subida_s": latencia_con_subida, "espera_subida_s": espera,
        "respuesta_tras_subir": fila(segunda), "linea_de_tiempo": linea})
    for nombre, ok in controles.items():
        print(f"  [{'OK' if ok else 'XX'}] {nombre}")
    return aprobada


def modo_libre(texto: str) -> bool:
    r = chat(texto, "libre")
    print(r["respuesta"])
    print(json.dumps({k: r["diagnostico"][k] for k in ("ruta", "intencion", "plan", "aviso", "incidentes", "uso_modelo")},
                     ensure_ascii=False, indent=1))
    return True


if __name__ == "__main__":
    modo = sys.argv[1] if len(sys.argv) > 1 else "referencia"
    funciones = {"referencia": modo_referencia, "escenarios": modo_escenarios, "apagado": modo_apagado,
                 "medicion": modo_medicion, "carga": modo_carga, "desconexion": modo_desconexion,
                 "inactividad": modo_inactividad}
    ok = modo_libre(" ".join(sys.argv[2:])) if modo == "libre" else funciones[modo]()
    sys.exit(0 if ok else 1)
