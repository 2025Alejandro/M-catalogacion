#!/bin/sh
# Arranque de la interfaz Streamlit sin salida a internet.
#
# Qué hace: el contenedor necesita la red «navegador» solo para que Docker publique 127.0.0.1:8501
# en el equipo. Esa red trae una ruta por defecto hacia fuera. Este script la borra, comprueba que no
# quede ninguna y después arranca Streamlit como usuario sin privilegios y sin capacidades, de modo
# que el proceso no puede volver a crear la ruta. Si no logra borrarla, el contenedor no arranca.
# Se relaciona con interfaz/Dockerfile y docker-compose.yml (cap_add: NET_ADMIN).
set -eu

if ip route show default | grep -q .; then
    ip route del default
fi
ip -6 route del default 2>/dev/null || true

if ip route show default | grep -q . || ip -6 route show default 2>/dev/null | grep -q .; then
    echo "arranque.sh: no se pudo quitar la ruta hacia internet; la interfaz no arranca." >&2
    exit 1
fi
echo "arranque.sh: sin ruta hacia internet; solo red local de Docker."

export HOME=/home/interfaz
exec setpriv --reuid=interfaz --regid=interfaz --init-groups --inh-caps=-all --bounding-set=-all --no-new-privs \
    streamlit run Inicio.py --server.address=0.0.0.0 --server.port=8501 --server.headless=true \
    --browser.gatherUsageStats=false --client.toolbarMode=minimal
