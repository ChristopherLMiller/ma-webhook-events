# Discord presence on a headless Raspberry Pi

Runs Discord (the [Vesktop](https://github.com/Vencord/Vesktop) client, which has arm64 builds
and a built-in rich presence server) on a virtual screen, with `discord_presence.py` next to it.
Needs a 64-bit OS and about 500 MB of free memory.

> Vesktop is not made by Discord. Discord's terms do not allow modified clients, so use it at
> your own risk.

1. Create an application at <https://discord.com/developers/applications>; its name is what
   Discord shows after "Listening to". Put its id in `DISCORD_CLIENT_ID` in `docker-compose.yml`,
   and set `MA_WEBHOOK_SECRET` and `VNC_PASSWORD`.
2. `docker compose up -d --build` in this folder.
3. Connect a VNC viewer to `<pi>:5900` (macOS: Finder → Go → Connect to Server →
   `vnc://<pi>:5900`) and log in to Discord in the Vesktop window.
4. In Vesktop: Settings → Vesktop Settings → turn on **Rich Presence (arRPC)**, then restart the
   container with `docker compose restart`.
5. Afterwards you can remove the `5900` port and empty `VNC_PASSWORD`; the login stays in the
   `vesktop` volume.
6. In Music Assistant add a webhook to the Webhook events plugin with URL
   `http://<pi>:8765/hook`, the same signing secret and only your user, and press **Send a test event**: `docker compose logs`
   shows "Received the test event".

Rich presence also needs **Settings → Activity Privacy → Share your detected activities** on in
Discord.
