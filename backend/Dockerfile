FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# Docker CLI (to launch job sandboxes), git (to fetch job commits), curl (health).
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl git docker.io \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY pyproject.toml ./
COPY src ./src
RUN pip install .

EXPOSE 8000
CMD ["uvicorn", "openfactory.api.app:app", "--host", "0.0.0.0", "--port", "8000"]
