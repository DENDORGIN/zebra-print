FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    XDG_CONFIG_HOME=/data/config \
    XDG_DATA_HOME=/data/share

RUN apt-get update \
    && apt-get install -y --no-install-recommends libcairo2 poppler-utils \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --system zebra \
    && useradd --system --gid zebra --home-dir /data --create-home zebra

WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
RUN python -m pip install --no-cache-dir . \
    && mkdir -p /data/config/zebra-print /data/share/zebra-print/jobs /data/share/zebra-print/templates \
    && chmod 700 /data/share/zebra-print/templates \
    && chown -R zebra:zebra /data

USER zebra
EXPOSE 8765
ENTRYPOINT ["zebra-print"]
