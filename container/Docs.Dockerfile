FROM public.ecr.aws/amazonlinux/amazonlinux@sha256:9de81335e303741c2ec502a073ab4a4f8c81f0fca8c9e69331c60f93960d9072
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
