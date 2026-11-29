# ============================================================================
# Dockerfile — Bond Pricing Agent (Pricing Obligataire par Comparables)
# Image Python légère, sécurisée (utilisateur non-root) et frugale.
# ============================================================================
FROM python:3.11-slim

# Empêche Python d'écrire des .pyc et force les logs en temps réel (stdout)
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    STREAMLIT_SERVER_PORT=8501 \
    STREAMLIT_SERVER_ADDRESS=0.0.0.0 \
    STREAMLIT_SERVER_HEADLESS=true \
    STREAMLIT_BROWSER_GATHER_USAGE_STATS=false

WORKDIR /app

# Installation des dépendances dans une couche dédiée (meilleur cache Docker)
COPY requirements.txt /app/requirements.txt
RUN pip install --upgrade pip && pip install -r /app/requirements.txt

# Copie uniquement du code applicatif (aucun fichier .env grâce à .dockerignore)
COPY pricing /app/pricing
COPY workflow /app/workflow
COPY agent /app/agent
COPY app /app/app
COPY sql /app/sql
COPY README.md /app/README.md

# Exécution sous utilisateur non-root (bonne pratique sécurité)
RUN useradd --create-home --shell /bin/bash appuser && chown -R appuser:appuser /app
USER appuser

EXPOSE 8501

# Vérification de santé native pour Docker / VM Staging
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8501/_stcore/health', timeout=3)" || exit 1

CMD ["streamlit", "run", "app/streamlit_app.py", "--server.port=8501", "--server.address=0.0.0.0"]
