FROM public.ecr.aws/amazonlinux/amazonlinux@sha256:9e9af0f7601231ecd771b27e649d6a6e857f3b527d269950c648cc5eaf4cfa1f AS base
RUN dnf -y upgrade --refresh && dnf -y install python3.14 libgomp '(expat >= 2.11.0-1.amzn2023.0.2)' && dnf clean all
FROM base AS dependencies
RUN dnf -y install python3.14-pip
RUN python3.14 -m venv /opt/venv
COPY requirements.txt /build/requirements.txt
RUN /opt/venv/bin/python -m pip install --require-hashes --only-binary=:all: --no-compile --no-cache-dir -r /build/requirements.txt
COPY wheels/*.whl /build/
COPY wheels/terminology-index.txt /build/terminology-index.txt
RUN --network=none cd /build && /opt/venv/bin/python -m pip install --no-deps --no-index --no-compile --require-hashes -r terminology-index.txt
RUN --network=none /opt/venv/bin/python -m pip install --no-deps --no-index --no-compile /build/nci_sip_mcp-*.whl /build/nci_sip_acceptance-*.whl
# Package installation belongs to the build stage, not the running administrator.
RUN /opt/venv/bin/python -m pip uninstall --yes pip
FROM base AS runtime
COPY --from=dependencies /opt/venv /opt/venv
COPY app /app
COPY bundle/operator-source.* /app/
RUN mkdir /state && chown 65532:65532 /state
ENV PATH=/opt/venv/bin:$PATH PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONPATH=/app/src:/app/acceptance/src:/app HOME=/tmp
WORKDIR /app
USER 65532:65532
EXPOSE 8081
STOPSIGNAL SIGTERM
HEALTHCHECK --interval=10s --timeout=5s CMD ["python", "-c", "import urllib.request; urllib.request.build_opener(urllib.request.ProxyHandler({})).open('http://127.0.0.1:8081/health',timeout=3).read()"]
ENTRYPOINT ["python", "-m", "scripts.companion_entry"]
