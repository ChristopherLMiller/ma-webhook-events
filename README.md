# Webhook events for Music Assistant

A [Music Assistant](https://music-assistant.io) community plugin that posts playback events as
JSON to webhooks, so other apps can act on them: a Discord rich presence, a light that follows
the music, a "now playing" page, a log of what each person listens to.

Add the plugin once, then add as many **webhooks** to it as you like, one per app. Each has its
own URL, authentication and events, and optionally the users and players it cares about.

## Setting up

1. Settings → Plugins → Add a plugin → **Webhook events**. It asks for nothing.
2. Open the plugin's settings and press **Add a webhook**. A section for it appears
   above the button.
3. Fill in its URL and whatever else it needs, and save. Press **Add a webhook** again for another.

Every webhook has these settings:

| Setting | What it does |
|---|---|
| Name | Heads its section, and is sent as `agent` in the payload. |
| Webhook URL | Where the events are posted (`http://` or `https://`). Nothing is sent while it is empty. |
| Signing secret | Optional. Signs every request (see [Verifying requests](#verifying-requests)). |
| Authorization header | Optional. Sent as `Authorization`, e.g. `Bearer <token>`. |
| Events to send | Any of the events below. Default: track changed, playback state, seek. |
| Only for these users | Empty means every user. |
| Only for these players | Empty means every player. |
| Skip playback without a user | Playback started from a speaker's own app has no user. |
| Include artwork URL | Adds `track.image_url`, the provider's own URL where there is one. |
| Only artists from these sources | Limits `artist_added` to artists from the chosen music sources, such as to leave out what a scan of local files finds. |
| Embed artwork the internet cannot reach | For artwork only this server serves (local files), also sends a 300 px copy as a data URL in `track.image_data`. |
| Timeout, retries | Advanced. Failed deliveries are retried with back-off; 4xx answers are not retried. |
| Send a test event | Posts a `test` event with the saved settings and shows the HTTP status the webhook answered with. |
| Remove this webhook | Deletes the webhook and its secrets right away. |

Saving a change reloads the plugin, with all its webhooks.

The plugin can only be added once. Versions before this one used an instance per webhook: remove
those instances before updating, then add the plugin again and add its webhooks.

## Events

| `event` | When | `data` |
|---|---|---|
| `track_changed` | A player starts another item, or a radio station another song | — |
| `playback_state_changed` | playing ↔ paused ↔ idle | `previous`, `state` |
| `seek` | The position jumps by more than 3 s | `from`, `to` |
| `queue_ended` | A queue played to its end | — |
| `track_played` | Music Assistant records a play (the scrobble report) | the report: `uri`, `name`, `artist`, `album`, `duration`, `seconds_played`, `fully_played`, … |
| `volume_changed` | Volume or mute changes (sent once it settles) | `volume`, `muted` |
| `power_changed` | A player is turned on or off | `powered` |
| `favorite_updated` | A user likes, dislikes or clears an item | `uri`, `media_type`, `favorite` (`true`, `false` or `null`) |
| `artist_added` | An artist is new in the library, from a search or a sync | `uri`, `name`, `mbid`, `sources` |
| `test` | The test button | `message` |

## Payload

Every request is a `POST` with `Content-Type: application/json`:

```json
{
  "version": 1,
  "id": "6f1c…",
  "event": "track_changed",
  "timestamp": 1797219684.572,
  "server_id": "…",
  "agent": "Discord presence",
  "player": { "id": "media_player.office", "name": "Office" },
  "user": { "id": "…", "username": "chris", "display_name": "Chris" },
  "track": {
    "queue_item_id": "…",
    "uri": "spotify://track/…",
    "media_type": "track",
    "name": "Song",
    "version": null,
    "artist": "Artist",
    "artists": ["Artist"],
    "album": "Album",
    "provider": "spotify--abc",
    "duration": 200,
    "image_url": "https://i.scdn.co/image/…",
    "state": "playing",
    "position": 0.0,
    "started_at": 1797219684.5,
    "ends_at": 1797219884.5,
    "added_by_autoplay": false
  },
  "data": {}
}
```

- `user` is the person who started the playback; it is `null` for playback without a user.
  `player` is `null` for `favorite_updated`, and both are `null` for `artist_added`.
- `track` is set for the queue events. `started_at` and `ends_at` are unix times derived from the
  position, ready for a progress bar or a Discord timer; they hold while `state` is `playing`.
- For a radio station, `track.name`, `artist` and `album` are the song on air and `track.stream`
  also holds the station.
- `track.image_data` is `null` unless the artwork is only reachable through this server; then it
  is a `data:image/…;base64,…` URL of a 300 px copy. A receiver such as Discord, which needs a
  public URL, uploads it somewhere public (the Discord example can post it to a channel webhook).
- No audio and no audio URL is ever sent; `track.uri` is Music Assistant's own id of the item.
- `id` is unique per delivery, also in the `X-MA-Delivery` header, so a receiver can ignore one it
  already handled.

## Verifying requests

Headers: `X-MA-Event`, `X-MA-Delivery`, `X-MA-Timestamp` and, with a signing secret,
`X-MA-Signature: sha256=<hex>`, the HMAC-SHA256 of `<X-MA-Timestamp>.<raw body>`:

```python
digest = hmac.new(secret.encode(), timestamp.encode() + b"." + body, hashlib.sha256).hexdigest()
ok = hmac.compare_digest(signature_header, f"sha256={digest}")
```

Refuse requests whose timestamp is more than a few minutes old to stop replays.

## Example: Discord rich presence

[`examples/discord_presence.py`](examples/discord_presence.py) runs on the computer with the Discord
app and shows "Listening to …" with the title, artist, artwork and a timer. Its docstring says how
to set it up. [`examples/discord-pi`](examples/discord-pi) runs it with a Discord client in
Docker on an always-on headless Raspberry Pi.

## Development

This repository follows the
[community provider template](https://github.com/music-assistant/community-provider-template):
`uv sync`, then `uv run pytest`, `uv run ruff check .`, `uv run mypy` and `uv run codespell`;
`scripts/run.sh` starts a server with the plugin loaded at <http://localhost:8095>.

### Releases

A pull request that changes `webhook_events/` gets its version and [changelog](CHANGELOG.md) from
its commit messages, as a commit added by a workflow. Merging it publishes the release once the
checks pass.

| Commit message | Version |
|---|---|
| `feat!: …`, or a `BREAKING CHANGE:` line | 1.2.3 → 2.0.0 |
| `feat: …` or `Add …` | 1.2.3 → 1.3.0 |
| `fix: …` or anything else | 1.2.3 → 1.2.4 |

## Licence

Apache-2.0.
