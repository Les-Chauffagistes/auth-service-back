# Squelette commun aux services Python (variante Prisma) : seuls le port et la liste
# des fichiers copiés changent d'un service à l'autre.
ARG PYTHON_VERSION=3.13

FROM python:${PYTHON_VERSION}-slim AS builder

WORKDIR /app

# Dépendances dans un venv : le runtime ne copie que lui, sans chemin dépendant de la version de Python
ENV VIRTUAL_ENV=/opt/venv \
    PATH=/opt/venv/bin:$PATH
# --without-pip : pip reste celui de l'image de base, le venv runtime n'embarque que les dépendances
RUN python -m venv --without-pip /opt/venv

# --only-binary :all: interdit toute compilation depuis un sdist : aucune toolchain (gcc, libpq-dev) n'est nécessaire.
# chauff-cmn vient de l'index privé, fourni via le build secret "pipindex" (jamais écrit dans une couche).
COPY requirements.txt .
RUN --mount=type=secret,id=pipindex \
    PIP_EXTRA_INDEX_URL="$(cat /run/secrets/pipindex 2>/dev/null || true)" \
    pip --python /opt/venv/bin/python install --no-cache-dir --require-hashes --only-binary :all: --trusted-host 172.16.0.1 -r requirements.txt

# Cache Prisma (query engine + CLI Node) à un chemin fixe, indépendant du HOME.
# PRISMA_NODEENV_CACHE_DIR n'est pas couvert par PRISMA_BINARY_CACHE_DIR : sans lui, nodeenv retombe
# sur ~/.cache/prisma-python/nodeenv et se réinstalle (~450M) à chaque démarrage du conteneur.
ENV PRISMA_BINARY_CACHE_DIR=/opt/prisma-cache \
    PRISMA_NODEENV_CACHE_DIR=/opt/prisma-cache/nodeenv
# Node pinné : sans version, nodeenv résout la "dernière", ce qui casse en CI (ValueError '0-alpha')
RUN python -m nodeenv --node=22.11.0 /opt/prisma-cache/nodeenv

COPY prisma ./prisma
# Génère le client (dans le venv) et bake le query engine + la CLI Node dans le cache
RUN prisma generate


FROM python:${PYTHON_VERSION}-slim AS runtime

# PYTHONUNBUFFERED : sinon les logs restent coincés sous Swarm (pas de TTY).
# PRISMA_* : mêmes chemins qu'au build, Prisma trouve les binaires bakés au lieu de les réinstaller.
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    VIRTUAL_ENV=/opt/venv \
    PATH=/opt/venv/bin:$PATH \
    PRISMA_BINARY_CACHE_DIR=/opt/prisma-cache \
    PRISMA_NODEENV_CACHE_DIR=/opt/prisma-cache/nodeenv \
    SERVER_PORT=8080

# curl : healthcheck. libatomic1 : requis par le binaire Node de Prisma.
RUN apt-get update && apt-get install -y --no-install-recommends curl libatomic1 \
    && rm -rf /var/lib/apt/lists/* \
    && addgroup --system app \
    && adduser --system --ingroup app --home /home/app app \
    && install -d -o app -g app /app

WORKDIR /app

COPY --from=builder /opt/venv /opt/venv
# Le cache Prisma doit appartenir à app : c'est lui qui exécute connect() et migrate deploy
COPY --from=builder --chown=app:app /opt/prisma-cache /opt/prisma-cache

COPY --chown=app:app --chmod=755 docker-entrypoint.sh ./
COPY --chown=app:app prisma ./prisma
COPY --chown=app:app main.py init.py ./
COPY --chown=app:app src ./src

USER app

EXPOSE 8080

HEALTHCHECK --interval=15s --timeout=5s --start-period=10s --retries=3 \
    CMD curl -fs "http://localhost:${SERVER_PORT}/health" || exit 1

# L'entrypoint lit les secrets et applique les migrations, puis exec la CMD : python reste PID 1 et reçoit SIGTERM
ENTRYPOINT ["./docker-entrypoint.sh"]
CMD ["python", "main.py"]
