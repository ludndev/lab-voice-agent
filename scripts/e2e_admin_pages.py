"""Browser end-to-end check of the admin configuration pages (T-052). Not run in CI.

It starts, on free loopback ports and with throw-away state:

1. a fake OpenAI-compatible server (aiohttp) with three behaviours selected by the path prefix:
   `/ok/v1` answers like a healthy provider, `/deny/v1` answers 401, `/slow/v1` answers after a
   delay (to observe the running state and the 409 of a second test);
2. the real API (`voicelab-api`) on a temporary SQLite database (migrated with Alembic), with a
   random admin key, fake provider keys in the environment and `ADMIN_DIST_DIR=admin/out`;
3. the Node driver `scripts/e2e_admin_pages.mjs`, which drives headless Chromium (Playwright)
   through login, agent, providers, channels and settings and asserts what it sees.

Prerequisites: `cd admin && pnpm install --frozen-lockfile && pnpm build` (or pass `--build`),
and Playwright with a Chromium build (default `/opt/node-tools`, override with `--node-tools`).

    uv --directory backend run python ../scripts/e2e_admin_pages.py [--build]

Everything it starts is stopped on exit. Exit status 0 when every check passed. The admin key and
the fake provider keys are random per run and never printed.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import httpx
from aiohttp import web

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"
SLOW_SECONDS = 4.0


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


# --------------------------------------------------------------------------- fake provider


def build_fake_app(seen: list[str]) -> web.Application:
    """Fake OpenAI-compatible endpoints. `seen` records the Authorization values it receives."""

    async def respond(request: web.Request) -> web.StreamResponse:
        seen.append(request.headers.get("Authorization", ""))
        mode = request.match_info["mode"]
        route = request.match_info["route"]
        if mode == "deny":
            return web.json_response({"error": {"message": "denied"}}, status=401)
        if mode == "slow":
            await asyncio.sleep(SLOW_SECONDS)
        if route == "chat/completions":
            response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
            await response.prepare(request)
            await response.write(b'data: {"choices":[{"delta":{"content":"Bonjour"}}]}\n\n')
            await asyncio.sleep(0.05)
            await response.write(b"data: [DONE]\n\n")
            return response
        if route == "audio/transcriptions":
            return web.json_response({"text": ""})
        if route == "audio/speech":
            response = web.StreamResponse(headers={"Content-Type": "audio/pcm"})
            await response.prepare(request)
            await response.write(b"\x00\x01" * 2400)
            return response
        return web.json_response({"error": "unknown"}, status=404)

    app = web.Application()
    app.router.add_post("/{mode}/v1/{route:.+}", respond)
    return app


class FakeProvider:
    """Runs the fake server on its own event loop in a thread."""

    def __init__(self, port: int) -> None:
        self.port = port
        self.seen: list[str] = []
        self._loop = asyncio.new_event_loop()
        self._ready = threading.Event()
        self._runner: web.AppRunner | None = None
        self._thread = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._runner = web.AppRunner(build_fake_app(self.seen))
        self._loop.run_until_complete(self._runner.setup())
        site = web.TCPSite(self._runner, "127.0.0.1", self.port)
        self._loop.run_until_complete(site.start())
        self._ready.set()
        self._loop.run_forever()

    def start(self) -> None:
        self._thread.start()
        if not self._ready.wait(10):
            raise RuntimeError("fake provider did not start")

    def stop(self) -> None:
        if self._runner is not None:
            future = asyncio.run_coroutine_threadsafe(self._runner.cleanup(), self._loop)
            future.result(10)
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(10)


# --------------------------------------------------------------------------- processes


def stop_process(process: subprocess.Popen[bytes], name: str) -> None:
    """Stops one process we started (never by name or pattern)."""
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(10)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(10)
    print(f"stopped {name} (pid {process.pid})", flush=True)


def wait_for_api(base_url: str, process: subprocess.Popen[bytes]) -> None:
    deadline = time.monotonic() + 40
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"the API exited early with status {process.returncode}")
        try:
            if httpx.get(f"{base_url}/healthz", timeout=2, trust_env=False).status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.3)
    raise RuntimeError("the API did not become healthy in 40 s")


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    parser.add_argument("--build", action="store_true", help="run `pnpm build` in admin/ first")
    parser.add_argument(
        "--node-tools", default="/opt/node-tools", help="folder with node_modules/playwright"
    )
    parser.add_argument(
        "--keep-artifacts", default="", help="folder where the driver writes screenshots"
    )
    args = parser.parse_args()

    dist = ROOT / "admin" / "out"
    if args.build:
        subprocess.run(["pnpm", "build"], cwd=ROOT / "admin", check=True)  # noqa: S607 (a developer tool run by hand)
    if not (dist / "admin" / "index.html").exists():
        print("admin/out is missing: run `pnpm build` in admin/ or pass --build", file=sys.stderr)
        return 2
    node = shutil.which("node")
    if node is None:
        print("node is required to drive the browser", file=sys.stderr)
        return 2

    admin_key = secrets.token_urlsafe(32)
    fake_keys = {
        "LLM_API_KEY": f"sk-e2e-llm-{secrets.token_hex(12)}",
        "STT_API_KEY": f"sk-e2e-stt-{secrets.token_hex(12)}",
        "TTS_API_KEY": f"sk-e2e-tts-{secrets.token_hex(12)}",
    }
    api_port, fake_port = free_port(), free_port()
    api_url = f"http://127.0.0.1:{api_port}"
    fake = FakeProvider(fake_port)
    tmp = Path(tempfile.mkdtemp(prefix="voicelab-e2e-"))
    api: subprocess.Popen[bytes] | None = None
    status = 1
    try:
        fake.start()
        env = {
            **os.environ,
            "APP_ENV": "dev",
            "ADMIN_API_KEY": admin_key,
            "DATABASE_URL": f"sqlite+aiosqlite:///{tmp / 'e2e.db'}",
            "ADMIN_DIST_DIR": str(dist),
            "API_HOST": "127.0.0.1",
            "API_PORT": str(api_port),
            "PUBLIC_BASE_URL": "https://voice.e2e.example",
            "LIVEKIT_PUBLIC_URL": "wss://livekit.e2e.example",
            "SLACK_ALLOWED_USER_IDS": "U0E2EAAAA,U0E2EBBBB",
            "TRANSCRIPT_RETENTION_DAYS": "0",
            "LLM_BASE_URL": "",
            **fake_keys,
        }
        for name in ("SLACK_BOT_TOKEN", "SLACK_APP_TOKEN", "SLACK_SIGNING_SECRET"):
            env.pop(name, None)
        subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            cwd=BACKEND,
            env=env,
            check=True,
            stdout=subprocess.DEVNULL,
        )
        api = subprocess.Popen(  # noqa: S603 (fixed argv)
            [str(Path(sys.executable).parent / "voicelab-api")],
            cwd=tmp,  # no .env is read from here
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        wait_for_api(api_url, api)
        print(f"api up on {api_url} (pid {api.pid}), fake provider on port {fake_port}", flush=True)

        driver_env = {
            **os.environ,
            "E2E_API_URL": api_url,
            "E2E_ADMIN_KEY": admin_key,
            "E2E_FAKE_URL": f"http://127.0.0.1:{fake_port}",
            "E2E_FAKE_KEYS": ",".join(fake_keys.values()),
            "E2E_SLOW_SECONDS": str(SLOW_SECONDS),
            "E2E_CLOSED_PORT": str(free_port()),
            "E2E_NODE_TOOLS": args.node_tools,
            "E2E_ARTIFACTS": args.keep_artifacts,
        }
        driver = subprocess.run(  # noqa: S603 (fixed argv)
            [node, str(ROOT / "scripts" / "e2e_admin_pages.mjs")], env=driver_env, check=False
        )
        status = driver.returncode
        print(f"fake provider received {len(fake.seen)} request(s)", flush=True)
    finally:
        if api is not None:
            stop_process(api, "voicelab-api")
        fake.stop()
        shutil.rmtree(tmp, ignore_errors=True)
    print("PASS" if status == 0 else "FAIL", flush=True)
    return status


if __name__ == "__main__":
    sys.exit(main())
