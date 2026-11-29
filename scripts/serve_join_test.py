"""Throwaway (T-011): serve scripts/join_test/ over plain HTTP on localhost.

http://localhost counts as a secure context, so the microphone works on this machine.
For a phone, put an HTTPS tunnel in front of this port (see docs/spike-slack-calls.md).
"""

from __future__ import annotations

import argparse
import contextlib
import functools
import http.server
from pathlib import Path

DIRECTORY = Path(__file__).resolve().parent / "join_test"


class JoinHandler(http.server.SimpleHTTPRequestHandler):
    """Serve the page at `/` and at `/join/` (the path used by the spike's join_url)."""

    def translate_path(self, path: str) -> str:
        if path.split("?", 1)[0].rstrip("/") == "/join":
            path = "/"
        return super().translate_path(path)


def main() -> None:
    parser = argparse.ArgumentParser(description="Serve the throwaway join test page")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--bind", default="127.0.0.1")
    args = parser.parse_args()
    handler = functools.partial(JoinHandler, directory=str(DIRECTORY))
    with http.server.ThreadingHTTPServer((args.bind, args.port), handler) as server:
        print(f"Serving {DIRECTORY} on http://localhost:{args.port}/ (Ctrl+C to stop)")
        with contextlib.suppress(KeyboardInterrupt):
            server.serve_forever()


if __name__ == "__main__":
    main()
