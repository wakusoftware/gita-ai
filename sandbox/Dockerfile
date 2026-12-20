# syntax=docker/dockerfile:1
# Imagen del sandbox de código (spec 7.8): Python con ciencia de datos y ML, sin red en
# ejecución. Cada sandbox es un contenedor desechable que crea el gestor (servicio `sandbox`).
FROM python:3.12-slim-trixie

# libgomp: OpenMP para LightGBM/XGBoost; fuentes para gráficos y documentos (Carlito y
# Liberation tienen las métricas de Calibri y Arial); LibreOffice sin interfaz para PDF (7.10).
RUN apt-get update \
 && apt-get install -y --no-install-recommends libgomp1 fonts-dejavu-core fonts-liberation2 \
      fonts-crosextra-carlito libreoffice-writer-nogui libreoffice-impress-nogui poppler-utils \
 && rm -rf /var/lib/apt/lists/*

ENV PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# Versiones fijadas (requirements.lock); sin dependencias implícitas.
COPY requirements.lock /tmp/requirements.lock
RUN pip install --root-user-action=ignore --no-deps -r /tmp/requirements.lock \
 && rm /tmp/requirements.lock

RUN useradd --uid 1000 --no-create-home --shell /usr/sbin/nologin sandbox \
 && mkdir -p /work \
 && chown 1000:1000 /work

COPY runtime/ /opt/sandbox/

# Caché de fuentes de matplotlib generada en la imagen (la raíz es de solo lectura).
ENV IPYTHONDIR=/tmp/ipython \
    MPLCONFIGDIR=/opt/sandbox/mpl \
    HOME=/tmp \
    XDG_CACHE_HOME=/tmp/.cache \
    MPLBACKEND=Agg
RUN mkdir -p /opt/sandbox/mpl && python -c "import matplotlib.pyplot" \
 && chmod -R a+rX /opt/sandbox

USER 1000:1000
WORKDIR /work
CMD ["python", "/opt/sandbox/kernel_start.py"]
