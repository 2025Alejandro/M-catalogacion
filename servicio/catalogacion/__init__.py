"""Núcleo de la fase final: motor de reglas, clasificadores, cliente del modelo, agente y monitoreo.

Qué hace: agrupa los módulos que usa la API Flask. El motor de reglas es una traducción a Python
del orquestador JavaScript del Avance 1 y 2 (src/chatbot); las pruebas de paridad recorren los
mismos casos de src/tests/casosPrueba.json.
Se relaciona con servicio/api/app.py (expone el agente) y con interfaz/ (Streamlit).
"""
