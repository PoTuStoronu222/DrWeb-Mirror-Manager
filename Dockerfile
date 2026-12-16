FROM python:3.12-slim-trixie
RUN apt-get update && apt-get install -y --no-install-recommends wine wine64 xvfb xauth ca-certificates coreutils && rm -rf /var/lib/apt/lists/* \
 && useradd --uid 10001 --create-home --shell /usr/sbin/nologin mirror \
 && install -d -m 0700 -o 10001 -g 10001 /state \
 && install -m 0600 -o 10001 -g 10001 /dev/null /state/.volume-ready
LABEL org.opencontainers.image.source="https://github.com/PoTuStoronu222/DrWeb-Mirror-Manager" org.opencontainers.image.version="0.1.10-alpha"
WORKDIR /app
COPY app/ /app/
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 HOME=/state/home
USER 10001:10001
EXPOSE 8095 8096
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8095/healthz',timeout=3).close()"
CMD ["python","/app/server.py"]
