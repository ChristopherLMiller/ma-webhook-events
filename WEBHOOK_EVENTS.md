# Music Assistant webhook events: receiver specification

This is the contract between the **Webhook events** plugin for Music Assistant (MA) and any
service that receives its events. It describes the HTTP request, the JSON payload of every event,
and how delivery behaves. Payload format version: **1**.

## 1. Concepts

- **Agent**: one webhook configured in the plugin. Each agent posts to exactly one URL, and has
  its own signing secret, its own set of events, and optional filters on users and players. A
  server can have many agents, so one receiver may get requests from several agents. The
  `agent` field names the agent that sent a request.
- **Server**: one Music Assistant installation, identified by `server_id`. A receiver can get
  events from several servers.
- **Player**: a speaker or group in MA. For queue events, the player id is also the queue id.
- **User**: the MA user who started the playback. Playback started outside MA, such as from a
  speaker's own app, has no user (`user` is `null`).
- **No audio is ever sent.** Payloads contain only metadata (titles, artists, durations,
  positions) and artwork. `uri` is MA's internal id of an item, not a playable address.

## 2. The HTTP request

Every event is one request:

```
POST <the agent's webhook URL>
Content-Type: application/json
User-Agent: MusicAssistant-Webhooks/1
X-MA-Event: <event name>             same as payload.event
X-MA-Delivery: <32 hex chars>        same as payload.id
X-MA-Timestamp: <unix seconds>       same as payload.timestamp, e.g. 1797219684.572
X-MA-Signature: sha256=<hex>         only when the agent has a signing secret
Authorization: <value>               only when the agent has an Authorization header set
```

The body is compact JSON (no whitespace) in UTF-8.

### 2.1 Responding

| Your response | What the plugin does |
|---|---|
| Any `2xx` | Delivered. The response body is ignored. `204 No Content` is fine. |
| `408`, `429`, or `5xx` | Retried (see 2.3). |
| Any other `4xx` (such as `400`, `401`, `403`, `404`) | Dropped, not retried. |
| No answer within the timeout (default 5 s, configurable 1 to 30 s) or a connection error | Retried. |

Answer quickly. If processing is slow, store the event and process it in the background.

### 2.2 Verifying the signature

With a signing secret, `X-MA-Signature` is `sha256=` followed by the lowercase hex HMAC-SHA256,
keyed with the secret, of: the exact `X-MA-Timestamp` header value, then a `.`, then the **raw
request body bytes**. Verify against the raw body **before** parsing it, because re-serialising
the JSON changes the bytes.

```python
import hashlib, hmac, time


def verify(secret: str, headers, raw_body: bytes, max_age: int = 300) -> bool:
    timestamp = headers.get("X-MA-Timestamp", "")
    try:
        if abs(time.time() - float(timestamp)) > max_age:
            return False  # too old: a replay
    except ValueError:
        return False
    digest = hmac.new(secret.encode(), timestamp.encode() + b"." + raw_body, hashlib.sha256)
    return hmac.compare_digest(headers.get("X-MA-Signature", ""), "sha256=" + digest.hexdigest())
```

```js
// Node.js
const crypto = require("crypto");
function verify(secret, headers, rawBody /* Buffer */, maxAge = 300) {
  const ts = headers["x-ma-timestamp"] || "";
  if (!(Math.abs(Date.now() / 1000 - Number(ts)) <= maxAge)) return false;
  const expected = "sha256=" + crypto.createHmac("sha256", secret)
    .update(Buffer.concat([Buffer.from(ts + "."), rawBody])).digest("hex");
  const given = Buffer.from(headers["x-ma-signature"] || "");
  return given.length === expected.length && crypto.timingSafeEqual(given, Buffer.from(expected));
}
```

Answer `401` when verification fails. The plugin will not retry it.

Retries keep the original timestamp. A retried request can therefore arrive up to about a minute
after its timestamp, so keep `max_age` at a few minutes.

### 2.3 Delivery guarantees

- **Order**: each agent sends one request at a time, in the order the events happened. Different
  agents send independently of each other.
- **Retries**: by default 2 retries (configurable 0 to 5), waiting 2 s, 4 s, 8 s, … (capped at
  30 s) between attempts. After the last attempt fails, the event is dropped and logged on the
  MA server.
- **At least once**: a request that timed out may still have been processed by you, and is
  then sent again. **Deduplicate on `id`** (or the `X-MA-Delivery` header).
- **Backlog**: up to 200 events wait per agent. While your receiver is down, the oldest waiting
  events are dropped first. Events still waiting when the plugin is reloaded (as saving any of
  its settings does) or the server stops are lost.
- **No replay of the current state**: when the server starts or an agent is (re)loaded, the plugin
  takes the current state as its starting point and sends nothing for it. A receiver that needs
  the "now playing" state has to keep the last state it was sent.

## 3. Payload envelope

Every event has the same top-level shape:

```json
{
  "version": 1,
  "id": "6f1c0e5a9b2d4c7e8f0a1b2c3d4e5f60",
  "event": "track_changed",
  "timestamp": 1797219684.572,
  "server_id": "a1b2c3d4e5f6...",
  "agent": "My CMS",
  "player": { "id": "media_player.office", "name": "Office" },
  "user": { "id": "3f2e...", "username": "chris", "display_name": "Chris" },
  "track": { ... },
  "data": { ... }
}
```

| Field | Type | Description |
|---|---|---|
| `version` | integer | Payload format version, currently `1`. Reject or log versions you do not know. |
| `id` | string | Unique id of this event (32 lowercase hex characters). Identical on retries. |
| `event` | string | The event name (section 5). |
| `timestamp` | number | When the event was created: unix time in seconds, 3 decimals. |
| `server_id` | string | Id of the Music Assistant server. |
| `agent` | string | Name of the webhook that sent it, or of the plugin when the webhook has no name. Users can rename both. |
| `player` | [Player](#41-player) or `null` | The player the event is about. `null` for `favorite_updated`, `artist_added` and `test`. |
| `user` | [User](#42-user) or `null` | The user the event is about. `null` for playback without a user, for `artist_added` and for `test`. |
| `track` | [Track](#43-track) or `null` | What the player plays. Only set for `track_changed`, `playback_state_changed` and `seek`. |
| `data` | object | Event-specific data (section 5). Always an object, `{}` when there is none. |

Treat unknown fields as optional and ignore them: later versions may add fields without
changing `version`.

## 4. Shared objects

### 4.1 Player

| Field | Type | Description |
|---|---|---|
| `id` | string | Stable id of the player in MA. Also the queue id. |
| `name` | string | Display name. Falls back to the id when the player is gone. |

### 4.2 User

| Field | Type | Description |
|---|---|---|
| `id` | string | Stable id of the MA user. Use this as the key, not the username. |
| `username` | string or `null` | Login name. `null` only when the user no longer exists. |
| `display_name` | string or `null` | Name to show. Falls back to `username`; `null` only when the user no longer exists. |

### 4.3 Track

What a player's queue is playing. Despite the name, it can also be a radio station, a podcast
episode, an audiobook, and so on (see `media_type`).

| Field | Type | Description |
|---|---|---|
| `queue_item_id` | string | Id of this entry in the queue. Playing the same song twice gives two ids. |
| `uri` | string | MA's id of the item, such as `spotify--abc123://track/4uLU6hMC`, `filesystem--x://track/123` or `library://track/42`. An identifier only, not playable. |
| `media_type` | string | One of `track`, `radio`, `podcast_episode`, `audiobook`, `audio_source`, `sound_effect`, `announcement`, `flow_stream`, `unknown` (in practice mostly the first four). |
| `name` | string | Title. For a radio station: the song on air when known, otherwise the station name. |
| `version` | string or `null` | Version of the title, such as `Remastered 2011` or `Live`. |
| `artist` | string or `null` | All artists as one display string, such as `Artist A, Artist B`. |
| `artists` | array of string | Artist names, possibly empty. |
| `album` | string or `null` | Album name. |
| `provider` | string or `null` | The instance id of the MA provider the item comes from, such as `spotify--abc123` or `library`. |
| `duration` | number or `null` | Length in seconds. `null` or `0` for live streams. |
| `image_url` | string or `null` | Artwork URL (section 4.4). `null` when there is no artwork or the agent does not include artwork. |
| `image_data` | string or `null` | Embedded artwork as a data URL (section 4.4). Usually `null`. |
| `state` | string | `playing`, `paused`, `idle` or `unknown`. |
| `position` | number | Position in seconds when the event was created, 2 decimals. |
| `started_at` | number | Unix time (s) at which position 0 was, or would have been, reached: `timestamp - position`. Only meaningful while `state` is `playing`. |
| `ends_at` | number or `null` | `started_at + duration`. `null` without a duration. Only meaningful while `state` is `playing`. |
| `added_by_autoplay` | boolean | `true` when MA added the item itself (radio mode / "don't stop the music"), not the user. |
| `stream` | [Stream](#45-stream) | **Only present** (not `null`, the key is absent) for live streams that report what is on air, such as radio. |

To show progress, compute `now - started_at` while `state` is `playing`. Freeze `position` while
paused.

### 4.4 Artwork: `image_url` and `image_data`

- For streaming services, `image_url` is usually the service's own public URL, such as
  `https://i.scdn.co/image/...`. It can be fetched from anywhere.
- For artwork that only the MA server can serve, such as that of local files, `image_url` points
  at the MA server: `http://<server>:8095/imageproxy/<id>?size=0&fmt=jpg`. It can be fetched from
  the same network only. In that case the agent can also send `image_data`: a `data:` URL
  (`data:image/jpeg;base64,...`, or `image/png`) of a copy of at most 300 × 300 pixels, typically
  15 to 60 KB. Decode it and store it yourself if you need it outside the network.
- `image_data` is `null` whenever `image_url` is public, or the agent turned embedding off.
- A good rule: prefer storing `image_data` when it is set, otherwise use `image_url` unless it
  contains `/imageproxy/` and your service is not on the same network.
- The same artwork arrives again with every event about the same item. Deduplicate by hashing it
  if you store it.

### 4.5 Stream

Present on `track` for live streams. The top-level `name`, `artist` and `album` of the track
already carry the song on air when it is known; `stream` keeps the separate values.

| Field | Type | Description |
|---|---|---|
| `title` | string or `null` | Title of the song on air. |
| `artist` | string or `null` | Artist of the song on air. |
| `album` | string or `null` | Album of the song on air. |
| `station` | string or `null` | Name of the station or stream. |

## 5. Events

Each agent sends only the events selected in its settings. By default those are
`track_changed`, `playback_state_changed` and `seek`. The agent's user and player filters apply to
every event: when an agent is limited to some users, events without a user are not sent.

### 5.1 `track_changed`

A player started playing another queue item, or a radio stream reported another song.

- `player`, `user`, `track`: set. `track` is the new item.
- `data`: `{}`
- Notes: the first item a player plays after the server started is reported once it is playing.
  Usually followed or preceded closely by `playback_state_changed`.

```json
{
  "version": 1,
  "id": "0d5f4b1e2a3c4d5e6f708192a3b4c5d6",
  "event": "track_changed",
  "timestamp": 1797219684.572,
  "server_id": "a1b2c3d4e5f6",
  "agent": "My CMS",
  "player": { "id": "media_player.office", "name": "Office" },
  "user": { "id": "3f2e9c", "username": "chris", "display_name": "Chris" },
  "track": {
    "queue_item_id": "8b1c2d3e",
    "uri": "spotify--abc123://track/4uLU6hMCjMI75M1A2tKUQC",
    "media_type": "track",
    "name": "Song Title",
    "version": null,
    "artist": "Artist A, Artist B",
    "artists": ["Artist A", "Artist B"],
    "album": "Album Name",
    "provider": "spotify--abc123",
    "duration": 200,
    "image_url": "https://i.scdn.co/image/ab67616d0000b273...",
    "image_data": null,
    "state": "playing",
    "position": 0.0,
    "started_at": 1797219684.5,
    "ends_at": 1797219884.5,
    "added_by_autoplay": false
  },
  "data": {}
}
```

Radio example (`track` only):

```json
{
  "queue_item_id": "c4d5e6f7",
  "uri": "tunein--x://radio/s12345",
  "media_type": "radio",
  "name": "Song On Air",
  "version": null,
  "artist": "Artist On Air",
  "artists": [],
  "album": null,
  "provider": "tunein--x",
  "duration": null,
  "image_url": "https://cdn-radiotime-logos.tunein.com/s12345q.png",
  "image_data": null,
  "state": "playing",
  "position": 1325.4,
  "started_at": 1797218359.2,
  "ends_at": null,
  "added_by_autoplay": false,
  "stream": {
    "title": "Song On Air",
    "artist": "Artist On Air",
    "album": null,
    "station": "My Radio Station"
  }
}
```

### 5.2 `playback_state_changed`

The playback state of a player changed.

- `player`, `user`, `track`: set. `track.state` is the new state.
- `data`:

| Field | Type | Description |
|---|---|---|
| `previous` | string | `playing`, `paused`, `idle` or `unknown` |
| `state` | string | The new state, same values |

```json
"data": { "previous": "playing", "state": "paused" }
```

### 5.3 `seek`

The position jumped by more than 3 seconds beyond what playback explains, within the same item.

- `player`, `user`, `track`: set. `track.position`, `started_at` and `ends_at` reflect the new
  position.
- `data`:

| Field | Type | Description |
|---|---|---|
| `from` | number | Position (s) where playback would have been without the seek. |
| `to` | number | New position (s). |

```json
"data": { "from": 42.17, "to": 120.0 }
```

### 5.4 `queue_ended`

A queue played to its end.

- `player`: set. `user`: the user of the last item, if any. `track`: `null`.
- `data`: `{}`

### 5.5 `track_played`

MA recorded a play of an item: the same report its scrobblers (such as Last.fm) receive, with how
long it played. Mostly sent when an item finishes or another starts; a report with `is_playing:
true` is an interim one for an item that is still playing, so the same item can be reported more
than once. Use this for listening history and statistics, keyed on the final report.

- `player`: set when known. `user`: set when known. `track`: `null`.
- `data`: the play report:

| Field | Type | Description |
|---|---|---|
| `uri` | string | MA's id of the item. |
| `media_type` | string | As in Track. |
| `name` | string | Title. |
| `version` | string or `null` | Version of the title. |
| `artist` | string or `null` | All artists as one string. |
| `artists` | array of string or `null` | Artist names. |
| `album` | string or `null` | Album. |
| `album_artist` | string or `null` | Album artist. |
| `duration` | number | Length in seconds. |
| `seconds_played` | integer | How long it played. |
| `fully_played` | boolean | Whether it played to (near) the end. |
| `is_playing` | boolean | Whether it is still playing (an interim report). |
| `image_url` | string or `null` | Artwork URL; may point at the MA server (no `image_data` here). |
| `mbid` | string or `null` | MusicBrainz recording id. |
| `artist_mbids` | array of string or `null` | MusicBrainz artist ids. |
| `album_mbid` | string or `null` | MusicBrainz release group id. |
| `album_artist_mbids` | array of string or `null` | MusicBrainz album artist ids. |
| `userid` | string or `null` | Same as `user.id`. |
| `player_id` | string or `null` | Same as `player.id`. |

```json
"data": {
  "uri": "spotify--abc123://track/4uLU6hMCjMI75M1A2tKUQC",
  "media_type": "track",
  "name": "Song Title",
  "duration": 200,
  "seconds_played": 195,
  "fully_played": true,
  "is_playing": false,
  "mbid": null,
  "artist": "Artist A, Artist B",
  "artists": ["Artist A", "Artist B"],
  "artist_mbids": null,
  "album": "Album Name",
  "album_mbid": null,
  "album_artist": "Artist A",
  "album_artist_mbids": null,
  "image_url": "https://i.scdn.co/image/ab67616d0000b273...",
  "version": null,
  "userid": "3f2e9c",
  "player_id": "media_player.office"
}
```

### 5.6 `volume_changed`

A player's volume or mute changed. Sent once the value has been stable for 0.75 s, so dragging a
slider gives one event.

- `player`: set. `user`: the user of what the player is playing, if any. `track`: `null`.
- `data`:

| Field | Type | Description |
|---|---|---|
| `volume` | integer or `null` | 0 to 100. `null` when the player has no volume. |
| `muted` | boolean or `null` | `null` when the player cannot mute. |

```json
"data": { "volume": 35, "muted": false }
```

### 5.7 `power_changed`

A player was turned on or off.

- `player`: set. `user`: the user of what the player is playing, if any. `track`: `null`.
- `data`: `{ "powered": true }` or `{ "powered": false }`

### 5.8 `favorite_updated`

A user liked, disliked or cleared an item.

- `player`: `null`. `user`: the user who did it. `track`: `null`.
- `data`:

| Field | Type | Description |
|---|---|---|
| `uri` | string | MA's id of the item. |
| `media_type` | string | `track`, `album`, `artist`, `playlist`, `radio`, `podcast`, `audiobook`, … |
| `favorite` | boolean or `null` | `true`: liked. `false`: disliked. `null`: cleared. |

```json
"data": { "uri": "library://album/17", "media_type": "album", "favorite": true }
```

### 5.9 `artist_added`

An artist is new in the library: someone added it, such as from a search, or a sync of a music
source found it. Artists the server only stores because one of their albums or tracks was added
are not sent, and neither is an artist it already knew.

- `player`, `user`, `track`: `null`. MA does not tell who added it, so an agent that is limited to
  some users does not get this event.
- An agent can be limited to some music sources, such as to leave out local files.
- `data`:

| Field | Type | Description |
|---|---|---|
| `uri` | string | MA's id of the artist in the library. |
| `name` | string | Name of the artist. |
| `mbid` | string or `null` | MusicBrainz artist id. Often `null`: MA looks it up after the artist is added. |
| `sources` | array of object | The music sources it was added from: `provider` (the domain, such as `ytmusic`) and `item_id` (its id there). |

```json
"data": {
  "uri": "library://artist/42",
  "name": "Artist A",
  "mbid": null,
  "sources": [{ "provider": "ytmusic", "item_id": "UC1234" }]
}
```

### 5.10 `test`

Sent when someone presses **Send a test event** in the agent's settings. Always sent, whatever
events the agent selected. The MA settings page shows the HTTP status you answer with.

- `player`, `user`, `track`: `null`.
- `data`: `{ "message": "Test event from Music Assistant" }`

## 6. Implementation checklist for a receiver

1. Accept `POST` with a JSON body on one endpoint. Read the **raw body** first.
2. If a signing secret is configured: verify the signature and timestamp (2.2), answer `401` on
   failure. If an Authorization header is configured, check it too.
3. Answer `2xx` within a second or two. Queue the work.
4. Deduplicate on `id`.
5. Route on `event`. Ignore unknown events with a `2xx` (new events may be added).
6. Key users on `user.id`, players on `(server_id, player.id)`.
7. Keep the last known "now playing" per player from `track_changed`,
   `playback_state_changed` and `seek`; use `track_played` for history.
8. Handle `null` for every field marked nullable, and the absence of `track.stream`.
9. Store artwork from `image_data` when present (4.4).
