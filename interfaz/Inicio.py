"""Chat del asistente del acervo (interfaz Streamlit de la fase final).

Qué hace: muestra la conversación, envía cada mensaje (o una imagen de muestra) a la API Flask y
enseña, debajo de cada respuesta, cómo respondió el agente: ruta (reglas, planeación, imagen),
intención, modelo, tokens y avisos. La página de monitoreo está en pages/1_Monitoreo.py.
Recibe: texto del usuario y selección de imagen.
Devuelve: nada; dibuja la página.
Se relaciona con cliente_api.py. El catálogo es ficticio y así se indica en pantalla.
"""
from __future__ import annotations

import uuid

import streamlit as st

import cliente_api as api

st.set_page_config(page_title="Acervo · Asistente", page_icon="🗂️", layout="wide")

SUGERENCIAS = [
    "¿De qué trata el material NT20045?",
    "Materiales sobre inundaciones",
    "¿En qué minuto dijeron que no habrá aumento?",
    "¿En qué materiales aparece Laura Mendoza?",
    "Entrevistas ingresadas esta semana",
    "¿Qué clima hará mañana?",
]

if "sesion" not in st.session_state:
    st.session_state.sesion = uuid.uuid4().hex[:16]
    st.session_state.mensajes = []


def enviar(texto: str, imagen_id: str | None = None) -> None:
    etiqueta = texto if not imagen_id else f"{texto} [imagen: {imagen_id}]"
    st.session_state.mensajes.append({"rol": "user", "texto": etiqueta, "imagen": imagen_id})
    try:
        resultado = api.chat(texto, st.session_state.sesion, imagen_id)
        st.session_state.mensajes.append({"rol": "assistant", "texto": resultado["respuesta"],
                                          "diagnostico": resultado["diagnostico"], "consulta": resultado["consulta"]})
    except api.ErrorAPI as error:
        st.session_state.mensajes.append({"rol": "assistant", "texto": f"⚠️ {error}", "diagnostico": None})


def panel_diagnostico(diag: dict, consulta: dict) -> None:
    uso = diag["uso_modelo"]
    with st.expander("Cómo respondió"):
        c1, c2, c3, c4 = st.columns(4)
        c1.metric("Ruta", diag["ruta"])
        c2.metric("Intención", diag["intencion"] or "—")
        c3.metric("Tokens (entrada/salida)", f"{uso['tokens_entrada']} / {uso['tokens_salida']}")
        c4.metric("Latencia total", f"{consulta['latencia_total_s']:.2f} s")
        st.caption(f"Modelo: {diag['modelo']} · llamadas al modelo: {uso['llamadas']} · "
                   f"{uso['tokens_por_segundo']} tokens/s · validación: {'aprobada' if diag['validacion'] else 'rechazada'}")
        if diag.get("aviso"):
            st.warning(diag["aviso"])
        if diag.get("svm"):
            st.write(f"SVM (Avance 2): **{diag['svm']['intencion']}** · margen {diag['svm']['margen']}"
                     f" · Reglas: **{diag['reglas']['intencion']}**")
        if diag.get("plan"):
            st.write("Plan JSON validado por el controlador:")
            st.json(diag["plan"])
        if diag.get("incidentes"):
            st.error(f"Incidentes registrados: {diag['incidentes']}")
        st.write("Registros recuperados:", diag["registros"])


with st.sidebar:
    st.header("Asistente del acervo")
    try:
        estado = api.salud()
        st.success(f"API en línea · modo **{estado['modo_modelo']}** · modelo: {estado['estado_modelo']}")
    except api.ErrorAPI as error:
        st.error(str(error))
    if st.button("Reiniciar conversación", use_container_width=True):
        try:
            api.reiniciar(st.session_state.sesion)
        except api.ErrorAPI:
            pass
        st.session_state.mensajes = []
        st.rerun()

    st.subheader("Consulta con imagen")
    try:
        lista = api.muestras()
    except api.ErrorAPI:
        lista = []
    if lista:
        elegida = st.selectbox("Imagen de muestra", [m["id"] for m in lista])
        archivo = api.CARPETA_MUESTRAS / f"{elegida}.jpg"
        if archivo.exists():
            st.image(str(archivo), caption="MUESTRA SIMULADA", use_container_width=True)
        if st.button("Clasificar esta imagen", use_container_width=True):
            enviar("¿Qué escena es esta imagen?", elegida)
            st.rerun()
    st.caption("La interfaz solo dibuja pantallas: el texto lo procesa el modelo local, que recibe las "
               "peticiones a través de la API Flask.")

st.title("Consulta del acervo histórico de noticias")
st.info("Catálogo de demostración con datos ficticios. Las respuestas salen del catálogo; el modelo local "
        "(Gemma 3 en vLLM) solo planea y redacta, y todo ID o timecode se valida antes de mostrarse.")

columnas = st.columns(len(SUGERENCIAS))
for columna, sugerencia in zip(columnas, SUGERENCIAS):
    if columna.button(sugerencia, use_container_width=True):
        enviar(sugerencia)
        st.rerun()

for mensaje in st.session_state.mensajes:
    with st.chat_message(mensaje["rol"]):
        st.markdown(mensaje["texto"].replace("\n", "  \n"))
        if mensaje.get("diagnostico"):
            panel_diagnostico(mensaje["diagnostico"], mensaje["consulta"])

if pregunta := st.chat_input("Pregunta por un ID, tema, frase, persona o fecha"):
    with st.spinner("Consultando…"):
        enviar(pregunta)
    st.rerun()
