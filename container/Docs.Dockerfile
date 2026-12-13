FROM public.ecr.aws/amazonlinux/amazonlinux@sha256:1c4790c50f55b2e7b1640de5c0f064f76065d52f81182763b54f968853fc34a3
RUN dnf -y upgrade --refresh && dnf -y install python3.14 '(expat >= 2.11.0-1.amzn2023.0.1)' && dnf clean all
COPY site /site
COPY scripts /app/scripts
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
USER 65532:65532
EXPOSE 8080
STOPSIGNAL SIGTERM
HEALTHCHECK --interval=10s --timeout=5s CMD ["python3.14", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/health',timeout=3).read()"]
ENTRYPOINT ["python3.14", "-m", "scripts.static_server", "--directory", "/site", "--host", "0.0.0.0", "--port", "8080"]
