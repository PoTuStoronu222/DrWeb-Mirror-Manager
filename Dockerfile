FROM python:3.12-slim-bookworm
RUN apt-get update && apt-get install -y --no-install-recommends wine wine64 xvfb xauth ca-certificates coreutils && rm -rf /var/lib/apt/lists/* \
 && useradd --uid 10001 --create-home --shell /usr/sbin/nologin mirror
LABEL org.opencontainers.image.source="https://github.com/PoTuStoronu222/DrWeb-Mirror-Manager" org.opencontainers.image.version="0.1.0-alpha"
WORKDIR /app
COPY app/ /app/
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 HOME=/state/home
USER 10001:10001
EXPOSE 8095
CMD ["python","/app/server.py"]
