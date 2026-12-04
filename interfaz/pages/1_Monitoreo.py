"""Página de monitoreo del modelo local: tokens, VRAM y GPU (plan, sección 6).

Qué hace: dibuja los paneles de la sección 6.1 con datos reales de la API: modelo en uso, tokens
por consulta, ejecución 100 % local, VRAM, demanda de GPU contra el tiempo (con el inicio y fin de
cada consulta marcados) y estado del servidor (métricas Prometheus de vLLM). Se refresca sola.
Recibe: nada; consulta /api/monitoreo/*.
Devuelve: nada; dibuja la página.
Se relaciona con cliente_api.py y catalogacion/monitoreo.py.
"""
from __future__ import annotations

from datetime import datetime

import altair as alt
import pandas as pd
import streamlit as st

import cliente_api as api

st.set_page_config(page_title="Monitoreo · Modelo local", page_icon="📈", layout="wide")
st.title("Monitoreo del modelo local")
st.caption("Valores medidos en la GPU del equipo. Con el modelo arriba, la VRAM alta es la reserva de vLLM "
           "(pesos + caché KV), no consumo de una consulta. Tras 10 min sin mensajes en el chat el modelo se "
           "baja de la GPU y la VRAM vuelve a reposo; el siguiente mensaje lo sube.")

segundos = st.sidebar.select_slider("Ventana de la gráfica", options=[60, 120, 300, 600, 1800, 3600], value=300,
                                    format_func=lambda s: f"{s // 60} min" if s >= 60 else f"{s} s")
intervalo = st.sidebar.select_slider("Refresco", options=[0, 2, 5, 10], value=2,
                                     format_func=lambda s: "manual" if s == 0 else f"cada {s} s")


def hora(ts: float) -> datetime:
    return datetime.fromtimestamp(ts)


def bandera(valor) -> str:
    return "✅" if valor is True else ("❌" if valor is False else "⏳")


def minutos(segundos: float) -> str:
    segundos = int(round(segundos))
    return f"{segundos // 60}:{segundos % 60:02d}"


ESTADOS_GPU = {"activo": "🟢 arriba en la GPU", "dormido": "⚪ abajo (en reposo, fuera de la GPU)",
               "subiendo": "🟡 subiendo a la GPU…", "bajando": "🟡 bajando de la GPU…",
               "desconocido": "🔴 sin respuesta del servidor"}


def texto_suspension(susp: dict | None) -> str:
    if not susp:
        return "siempre arriba (bajada por inactividad desactivada)"
    texto = ESTADOS_GPU.get(susp["estado"], susp["estado"])
    if susp["estado"] == "activo":
        if susp.get("llamadas_en_curso"):
            texto += " · respondiendo"
        elif susp.get("segundos_para_bajar") is not None:
            texto += f" · se baja en {minutos(susp['segundos_para_bajar'])} sin chat"
    elif susp["estado"] == "dormido":
        texto += " · sube con el próximo mensaje"
    return texto


def dibujar() -> None:
    try:
        resumen = api.monitoreo_resumen()
        serie = api.monitoreo_gpu(segundos)
        consultas = api.monitoreo_consultas(50)
    except api.ErrorAPI as error:
        st.error(str(error))
        return

    modelo, servidor, local, gpu = resumen["modelo"], resumen["servidor"], resumen["local"], resumen["gpu"]
    lista = consultas["consultas"]
    ultima = lista[-1] if lista else None
    ultima_gpu = gpu.get("ultima") or {}

    c1, c2, c3, c4 = st.columns(4)
    with c1.container(border=True):
        st.markdown("**Modelo en uso**")
        st.write(f"{modelo['nombre']} · {modelo['estado']}")
        if modelo.get("modo") == "vllm":
            st.write(texto_suspension(modelo.get("suspension")))
        st.caption(f"{modelo['origen']} · {modelo['cuantizacion']} · contexto máx. {modelo.get('contexto_maximo') or '—'} tokens")
    with c2.container(border=True):
        st.markdown("**Tokens (última consulta)**")
        if ultima:
            st.write(f"entrada {ultima['tokens_entrada']} · salida {ultima['tokens_salida']} · total {ultima['tokens_total']}")
            st.caption(f"{ultima['tokens_por_segundo']} tokens/s · ruta {ultima['ruta']}")
        else:
            st.write("sin consultas aún")
    with c3.container(border=True):
        st.markdown("**VRAM**")
        if ultima_gpu:
            st.write(f"{ultima_gpu['vram_mib'] / 1024:.2f} / {ultima_gpu['vram_total_mib'] / 1024:.2f} GB")
            pico = ultima and ultima.get("vram_pico_mib")
            st.caption(f"{gpu['nombre']} · pico última consulta: {pico / 1024:.2f} GB" if pico else gpu["nombre"])
        else:
            st.write("sin lectura de GPU")
            st.caption(gpu.get("error") or "")
    with c4.container(border=True):
        st.markdown("**Ejecución 100 % local**")
        st.write(f"{bandera(local['servidor_privado'])} modelo solo en la red interna de Docker"
                 f"\n\n{bandera(local.get('api_sin_ruta_a_internet') and api.sin_ruta_a_internet())}"
                 f" API e interfaz sin ruta a internet"
                 f"\n\n{bandera(local['sin_claves_externas'])} sin claves de API externas"
                 f"\n\n{bandera(local['modelo_sin_conexion'])} modelo cargado sin conexión"
                 f"\n\n{bandera((local.get('prueba_desconexion') or {}).get('aprobada'))} prueba de desconexión")

    st.subheader("Demanda de GPU")
    muestras = pd.DataFrame(serie["muestras"])
    if muestras.empty:
        st.info("Sin muestras de GPU todavía (el muestreador lee nvidia-smi cada segundo).")
    else:
        muestras["hora"] = muestras["t"].map(hora)
        muestras["VRAM (%)"] = muestras["vram_mib"] / muestras["vram_total_mib"] * 100
        largo = muestras.rename(columns={"util": "Utilización de GPU (%)"}).melt(
            id_vars="hora", value_vars=["Utilización de GPU (%)", "VRAM (%)"], var_name="serie", value_name="valor")
        lineas = alt.Chart(largo).mark_line(interpolate="step-after").encode(
            x=alt.X("hora:T", title="tiempo"), y=alt.Y("valor:Q", title="%", scale=alt.Scale(domain=[0, 100])),
            color=alt.Color("serie:N", legend=alt.Legend(orient="bottom")),
            strokeDash=alt.condition(alt.datum.serie == "VRAM (%)", alt.value([4, 3]), alt.value([1, 0])))
        capas = [lineas]
        if serie["consultas"]:
            marcas = pd.DataFrame(serie["consultas"])
            marcas["inicio_h"], marcas["fin_h"] = marcas["inicio"].map(hora), marcas["fin"].map(hora)
            capas.insert(0, alt.Chart(marcas).mark_rect(opacity=0.15, color="#888").encode(
                x="inicio_h:T", x2="fin_h:T", tooltip=["mensaje", "id"]))
        st.altair_chart(alt.layer(*capas).properties(height=280), use_container_width=True)

    eventos = (modelo.get("suspension") or {}).get("eventos") or []
    if eventos:
        with st.expander(f"Bajadas y subidas del modelo ({len(eventos)})"):
            filas = [{"hora": hora(e["t"]).strftime("%H:%M:%S"), "evento": e["evento"], "motivo": e.get("motivo", e.get("error")),
                      "duración (s)": e.get("duracion_s"), "VRAM antes (MiB)": e.get("vram_antes_mib"),
                      "VRAM después (MiB)": e.get("vram_despues_mib")} for e in reversed(eventos)]
            st.dataframe(pd.DataFrame(filas), use_container_width=True, hide_index=True)

    st.subheader("Estado del servidor (Prometheus de vLLM)")
    if servidor.get("disponible"):
        s1, s2, s3, s4 = st.columns(4)
        kv = servidor.get("vllm:kv_cache_usage_perc", servidor.get("vllm:gpu_cache_usage_perc"))
        ttft = servidor.get("vllm:time_to_first_token_seconds") or {}
        e2e = servidor.get("vllm:e2e_request_latency_seconds") or {}
        s1.metric("Solicitudes activas", f"{servidor.get('vllm:num_requests_running', 0):.0f}")
        s2.metric("Uso de caché KV", f"{kv * 100:.1f} %" if kv is not None else "—")
        s3.metric("Tiempo al primer token (prom.)", f"{ttft['promedio']:.3f} s" if ttft.get("promedio") else "—")
        s4.metric("Latencia total (prom.)", f"{e2e['promedio']:.2f} s" if e2e.get("promedio") else "—")
        st.caption(f"Tokens acumulados: entrada {servidor.get('vllm:prompt_tokens_total', 0):.0f} · "
                   f"salida {servidor.get('vllm:generation_tokens_total', 0):.0f} · métricas leídas: "
                   f"{', '.join(servidor.get('disponibles', []))}")
    else:
        st.warning(f"Servidor del modelo no disponible: {servidor.get('error', modelo['estado'])}")

    st.subheader("Consultas recientes")
    if lista:
        tabla = pd.DataFrame(lista)[["mensaje", "ruta", "intencion", "modelo", "tokens_entrada", "tokens_salida",
                                     "latencia_total_s", "vram_antes_mib", "vram_pico_mib", "util_pico", "aviso"]]
        st.dataframe(tabla.iloc[::-1], use_container_width=True, hide_index=True)
    if consultas["incidentes"]:
        st.subheader("Incidentes (citas inventadas, tiempos agotados, modelo apagado)")
        st.dataframe(pd.DataFrame(consultas["incidentes"]).iloc[::-1], use_container_width=True, hide_index=True)
    st.caption(local["nota"])


if intervalo:
    st.fragment(run_every=intervalo)(dibujar)()
else:
    dibujar()
