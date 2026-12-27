# Build the wheels using docs/container.md#local-builds-and-dependency-lock first.
# The image uses AL2023's Python 3.14.
FROM public.ecr.aws/amazonlinux/amazonlinux@sha256:9e9af0f7601231ecd771b27e649d6a6e857f3b527d269950c648cc5eaf4cfa1f AS base
RUN dnf -y upgrade --refresh && dnf -y install python3.14 libgomp '(expat >= 2.11.0-1.amzn2023.0.2)' && dnf clean all

FROM base AS dependencies
RUN dnf -y install python3.14-pip
RUN python3.14 -m venv /opt/venv
ARG REQUIREMENTS=container/requirements-amd64.txt
COPY ${REQUIREMENTS} /build/requirements.txt
RUN /opt/venv/bin/python -m pip install --require-hashes --only-binary=:all: --no-compile --no-cache-dir -r /build/requirements.txt
COPY dist/*.whl /build/
COPY dist/terminology-index.txt /build/terminology-index.txt
RUN --network=none cd /build && /opt/venv/bin/python -m pip install --no-deps --no-index --no-compile --require-hashes -r terminology-index.txt
RUN --network=none /opt/venv/bin/python -m pip install --no-deps --no-index --no-compile /build/nci_sip_mcp-*.whl
# Installation belongs to the build stage; the server runtime needs no package installer.
RUN /opt/venv/bin/python -m pip uninstall --yes pip

FROM base AS runtime
ARG VERSION
ARG REVISION
ARG SOURCE
LABEL org.opencontainers.image.version=$VERSION \
      org.opencontainers.image.revision=$REVISION \
      org.opencontainers.image.source=$SOURCE
COPY --from=dependencies /opt/venv /opt/venv
ENV PATH=/opt/venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HF_HOME=/model-cache \
    HF_HUB_OFFLINE=1 \
    TRANSFORMERS_OFFLINE=1 \
    NCI_SIP_DATA_DIR=/data \
    NCI_SIP_EMBEDDING_PROVIDER=sentence-transformers \
    NCI_SIP_TRANSPORT=streamable-http \
    NCI_SIP_HTTP_HOST=0.0.0.0 \
    NCI_SIP_HTTP_AUTH_MODE=required \
    NCI_SIP_HTTP_SESSIONS=stateless \
    NCI_SIP_HTTP_REQUIRE_INDEX=1
USER 65532:65532
EXPOSE 8000
STOPSIGNAL SIGTERM
# Allow 180s for the external model/index cold start, matching the smoke startup bound.
# Thereafter three failures at 30s intervals mark unhealthy; each request has a 3s bound.
HEALTHCHECK --interval=30s --timeout=5s --start-period=180s --retries=3 CMD ["python", "-c", "import os, urllib.request; urllib.request.build_opener(urllib.request.ProxyHandler({})).open('http://127.0.0.1:' + os.getenv('NCI_SIP_HTTP_PORT', '8000') + '/health', timeout=3).close()"]
ENTRYPOINT ["/opt/venv/bin/python", "-m", "nci_sip_mcp.container_entry"]
