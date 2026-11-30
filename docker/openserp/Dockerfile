# Self-hosted OpenSERP sidecar built from the official release binary.
# This avoids depending on the large prebuilt Chrome image from Docker Hub.
FROM python:3.11-slim

ARG OPENSERP_VERSION=0.8.22
ARG OPENSERP_SHA256=1ff03e489103b72a29978698fab979f8329f7111f38fecb69256fe942b6ab10e

RUN sed -i 's|http://deb.debian.org|https://mirrors.cloud.tencent.com|g' /etc/apt/sources.list.d/debian.sources \
    && apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates \
        chromium \
        fonts-liberation \
        mupdf-tools \
        tini \
        wget \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 1001 --shell /bin/sh openserp

ADD https://github.com/karust/openserp/releases/download/v${OPENSERP_VERSION}/openserp-linux-amd64-${OPENSERP_VERSION}.tgz /tmp/openserp.tgz

RUN echo "${OPENSERP_SHA256}  /tmp/openserp.tgz" | sha256sum -c - \
    && mkdir -p /opt/openserp \
    && tar -xzf /tmp/openserp.tgz -C /opt/openserp \
    && chmod 0755 /opt/openserp/openserp \
    && chown -R openserp:openserp /opt/openserp \
    && rm /tmp/openserp.tgz \
    && printf '%s\n' '#!/bin/sh' 'exec /usr/bin/chromium --no-sandbox --disable-dev-shm-usage "$@"' > /usr/local/bin/chromium-container \
    && chmod 0755 /usr/local/bin/chromium-container

WORKDIR /opt/openserp
USER openserp

ENV OPENSERP_APP_BROWSER_PATH=/usr/local/bin/chromium-container \
    OPENSERP_SERVER_HOST=0.0.0.0 \
    OPENSERP_SERVER_PORT=7000

EXPOSE 7000

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD wget --quiet --tries=1 --spider "http://127.0.0.1:${OPENSERP_SERVER_PORT}/health" || exit 1

ENTRYPOINT ["/usr/bin/tini", "--", "/opt/openserp/openserp"]
CMD ["serve", "-a", "0.0.0.0", "-p", "7000"]
