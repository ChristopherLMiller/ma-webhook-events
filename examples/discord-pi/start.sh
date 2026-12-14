#!/bin/sh
# Start the virtual display, VNC for logging in, Vesktop and the webhook receiver.
set -eu
rm -f /tmp/.X99-lock
Xvfb :99 -screen 0 1280x800x24 -nolisten tcp &
sleep 2
fluxbox >/dev/null 2>&1 &
if [ -n "${VNC_PASSWORD:-}" ]; then
    x11vnc -display :99 -forever -shared -quiet -passwd "$VNC_PASSWORD" -rfbport 5900 &
fi
# the container is the sandbox; Chromium's own sandbox needs privileges Docker does not give
vesktop --no-sandbox --disable-gpu >/dev/null 2>&1 &
exec python3 /app/discord_presence.py
