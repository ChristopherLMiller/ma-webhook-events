# Changelog

Written from the commit messages by `scripts/prepare_release.py`, on every pull request.

## 1.1.0

### New

- Send an event when an artist is added to the library

## 1.0.2

### Fixed

- Show the Add a webhook button below the webhooks you have

## 1.0.1

### Fixed

- Replace the misshapen icon with a music note sending an event

## 1.0.0

The first release.

- Posts playback events as JSON to your webhooks: track changes, play state, seeks, the end of a
  queue, plays, volume, power and favorites.
- Add as many webhooks as you like from the plugin's settings, each with its own URL, signing
  secret, authorization header, events, users and players.
- Sends the player, the user, the track details and the artwork along, and never audio.
- Send a test event to any webhook from its settings.

If you installed an earlier version by hand, remove its instances and its `webhook_events` folder
first, then add the plugin and its webhooks again.
