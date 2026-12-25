# syntax=docker/dockerfile:1.7
# firewalla-nts-top: dashboard and editor for the NTS time setup on a Firewalla.
# Runs as 1000:1000 with a read-only rootfs. Dependabot keeps the base image digest current.

# ---------------------------------------------------------------- build ----
FROM python:3.15-slim-trixie@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d AS build
ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONDONTWRITEBYTECODE=1
WORKDIR /src
COPY requirements.txt ./
# venv without pip: the runtime image ships no package installer.
RUN python -m venv --without-pip /opt/venv \
 && python -m pip --python /opt/venv/bin/python install \
      --require-hashes --no-deps --only-binary=:all: -r requirements.txt
COPY ntstop /app/ntstop
RUN /opt/venv/bin/python -m compileall -q /app /opt/venv \
 && printf '#!/bin/sh\nexec /opt/venv/bin/python -m ntstop "$@"\n' > /app/ntstop.sh \
 && chmod 0755 /app/ntstop.sh

# -------------------------------------------------------------- runtime ----
FROM python:3.15-slim-trixie@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d
LABEL org.opencontainers.image.title="firewalla-nts-top" \
      org.opencontainers.image.description="Dashboard and editor for the NTS time setup on a Firewalla" \
      org.opencontainers.image.source="https://github.com/upmcplanetracker/firewalla-nts-top" \
      org.opencontainers.image.licenses="MIT"

# openssh-client, and tini as PID 1 (see ENTRYPOINT). ssh refuses to run without a passwd entry for
# the current UID.
# APT_REFRESH: CI passes a per-run value so a cached layer can't ship stale Debian packages.
ARG APT_REFRESH=none
RUN echo "apt refresh: ${APT_REFRESH}" \
 && apt-get update \
 && apt-get upgrade -y --no-install-recommends \
 && apt-get install -y --no-install-recommends openssh-client tini \
 && rm -rf /var/lib/apt/lists/* \
 && python -m pip uninstall -y -q pip \
 && groupadd --gid 1000 ntstop \
 && useradd --uid 1000 --gid 1000 --no-create-home --home-dir /tmp \
      --shell /usr/sbin/nologin ntstop

COPY --from=build /opt/venv /opt/venv
COPY --from=build /app/ntstop /app/ntstop
COPY --from=build /app/ntstop.sh /usr/local/bin/ntstop

# Build identity, shown in the startup summary (late, so it never busts the layer cache).
ARG BUILD_REF=unknown
ARG BUILD_SHA=unknown
ENV NTSTOP_BUILD_REF=$BUILD_REF \
    NTSTOP_BUILD_SHA=$BUILD_SHA

ENV PATH=/opt/venv/bin:$PATH \
    PYTHONPATH=/app \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    HOME=/tmp \
    TERM=xterm-256color \
    COLORTERM=truecolor \
    WEB_ENABLED=true \
    WEB_BIND=*:8084

USER 1000:1000
WORKDIR /tmp
HEALTHCHECK --interval=60s --timeout=30s --start-period=30s --retries=3 \
  CMD ["ntstop", "healthcheck"]
# ssh leaves a process for reusing its connection, which PID 1 inherits. tini cleans it up when it
# ends; ntstop as PID 1 left a zombie per connection. -s: also when the container already has an
# init (RunInit=true, --init).
ENTRYPOINT ["/usr/bin/tini", "-s", "--", "ntstop"]
CMD ["web"]
