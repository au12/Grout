# syntax=docker/dockerfile:1.7
FROM python:3.13-slim-trixie

LABEL org.opencontainers.image.title="Grout" \
      org.opencontainers.image.description="Paste a GigaPan link, get the full-resolution image: a lossless pyramidal TIFF, Preview-sized parts, snapshots and a zoomable viewer." \
      org.opencontainers.image.source="https://github.com/au12/grout" \
      org.opencontainers.image.licenses="MIT" \
      net.unraid.docker.icon="https://raw.githubusercontent.com/au12/grout/main/icon.png" \
      net.unraid.docker.webui="http://[IP]:[PORT:8080]/"

# libvips crops parts, snapshots and viewer exports straight out of the TIFF without loading it whole.
RUN apt-get update \
 && apt-get install -y --no-install-recommends libvips42t64 tini tzdata ca-certificates \
 && rm -rf /var/lib/apt/lists/*

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    XDG_CACHE_HOME=/tmp/.cache \
    GROUT_DATA=/config \
    GROUT_OUTPUT=/output \
    GROUT_PORT=8080 \
    PUID=99 \
    PGID=100 \
    UMASK=002 \
    TZ=Etc/UTC

WORKDIR /app
COPY requirements.txt ./
RUN pip install -r requirements.txt \
 && python -c "import pyvips; print('libvips', pyvips.version(0), pyvips.version(1), pyvips.version(2))"
COPY grout ./grout
COPY --chmod=755 docker/entrypoint.sh /usr/local/bin/entrypoint.sh
RUN python -m compileall -q grout

EXPOSE 8080
VOLUME ["/config", "/output"]
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import os,urllib.request; urllib.request.urlopen('http://127.0.0.1:%s/api/health' % os.environ.get('GROUT_PORT','8080'), timeout=4)" || exit 1

ENTRYPOINT ["/usr/bin/tini", "--", "/usr/local/bin/entrypoint.sh"]
CMD ["python", "-m", "grout", "serve"]
