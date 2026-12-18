"""
Print every webhook event Music Assistant sends, to see what arrives while testing.

Run ``uv run python examples/log_receiver.py`` (or plain ``python3``: it needs nothing but
Python), then set the Webhook URL of a webhook to ``http://<this computer>:8765/hook``; with the
test server on the same computer that is ``http://127.0.0.1:8765/hook``.

Environment variables:
    MA_WEBHOOK_SECRET   the signing secret of the webhook; the signature is checked when set
    PORT                the port to listen on (default 8765)
    SHOW_IMAGE_DATA     set to 1 to print track.image_data in full instead of shortened
"""

import hashlib
import hmac
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SECRET = os.environ.get("MA_WEBHOOK_SECRET", "")
PORT = int(os.environ.get("PORT", "8765"))
SHOW_IMAGE_DATA = os.environ.get("SHOW_IMAGE_DATA") == "1"


class Handler(BaseHTTPRequestHandler):
    """Print each POST and answer 204."""

    def do_POST(self) -> None:
        """Print the headers that matter and the payload."""
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        signature = "not signed"
        if SECRET:
            timestamp = self.headers.get("X-MA-Timestamp", "")
            digest = hmac.new(SECRET.encode(), timestamp.encode() + b"." + body, hashlib.sha256)
            ok = hmac.compare_digest(
                self.headers.get("X-MA-Signature", ""), f"sha256={digest.hexdigest()}"
            )
            signature = "signature OK" if ok else "SIGNATURE MISMATCH"
        payload = json.loads(body)
        track = payload.get("track") or {}
        if track.get("image_data") and not SHOW_IMAGE_DATA:
            track["image_data"] = track["image_data"][:60] + f"… ({len(body)} bytes in all)"
        print(  # noqa: T201
            f"\n=== {self.headers.get('X-MA-Event')} ({signature}, "
            f"auth: {self.headers.get('Authorization', '-')})\n" + json.dumps(payload, indent=2),
            flush=True,
        )
        self.send_response(204)
        self.end_headers()

    def log_message(self, *args: object) -> None:
        """Keep the output to the payloads."""


if __name__ == "__main__":
    print(f"Listening on port {PORT}, path /hook", flush=True)  # noqa: T201
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()  # noqa: S104
