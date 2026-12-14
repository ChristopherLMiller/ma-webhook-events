# Discord rich presence for Music Assistant on a headless Raspberry Pi (arm64) or any Linux box.
# Runs Vesktop (a Discord client with arm64 builds and a built-in rich presence server, arRPC)
# on a virtual display, a VNC server for the one-time login, and the webhook receiver.
FROM ubuntu:24.04

ARG VESKTOP_URL=""
ENV DEBIAN_FRONTEND=noninteractive \
    DISPLAY=:99 \
    XDG_RUNTIME_DIR=/run/discord \
    HOME=/home/discord

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates curl xvfb x11vnc fluxbox \
        python3 python3-aiohttp python3-pip fonts-noto-color-emoji \
    && ARCH="$(dpkg --print-architecture)" \
    && curl -fsSL -o /tmp/vesktop.deb "${VESKTOP_URL:-https://vencord.dev/download/vesktop/${ARCH}/deb}" \
    && apt-get install -y /tmp/vesktop.deb \
    && rm -rf /tmp/vesktop.deb /var/lib/apt/lists/* \
    && pip3 install --no-cache-dir --break-system-packages pypresence \
    && useradd --create-home --uid 1000 discord \
    && mkdir -p /run/discord && chown discord /run/discord && chmod 700 /run/discord

COPY discord_presence.py /app/discord_presence.py
COPY discord-pi/start.sh /app/start.sh

USER discord
EXPOSE 8765 5900
CMD ["/app/start.sh"]
