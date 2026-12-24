FROM python:3.13-slim

# The unified product release version (vX.Y.Z); source builds keep "dev".
ARG OPENFACTORY_VERSION=dev
ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    OPENFACTORY_VERSION=${OPENFACTORY_VERSION}

# Docker CLI (to launch job sandboxes and drive Compose from the backend),
# the Compose plugin/binary (stack upgrades and gateway re-creations), git (to
# fetch job commits), curl (health). Debian splits the client out of
# docker.io, so install docker-cli explicitly; the daemon is the host's,
# reached through the mounted socket.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl git docker-cli docker-compose \
    && rm -rf /var/lib/apt/lists/*

# `openfactory reset` sweeps images by label so it can clean up even when the
# generated Compose file is already gone.
LABEL openfactory.managed=true \
    org.opencontainers.image.version=${OPENFACTORY_VERSION}

WORKDIR /app
COPY pyproject.toml ./
COPY openfactory ./openfactory
RUN pip install .

EXPOSE 8000
CMD ["uvicorn", "openfactory.api.app:app", "--host", "0.0.0.0", "--port", "8000"]
