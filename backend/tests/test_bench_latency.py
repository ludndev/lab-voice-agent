"""T-062: scripts/bench_latency.py against fake OpenAI-compatible servers on 127.0.0.1."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import socket
import sys
import threading
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from aiohttp import web

REPO = Path(__file__).resolve().parents[2]


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "bench_latency", REPO / "scripts" / "bench_latency.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["bench_latency"] = module
    spec.loader.exec_module(module)
    return module


bench = _load()

# Fabricated at runtime: never a literal that looks like a real credential.
KEY = "".join(["fake", "-bench-", "key-", "0123456789"])


class FakeProvider:
    """An OpenAI-compatible server in its own thread; delays in seconds, per endpoint."""

    def __init__(self, *, llm: float = 0.0, stt: float = 0.0, tts: float = 0.0) -> None:
        self.delays = {"llm": llm, "stt": stt, "tts": tts}
        self.cold_extra = 0.0  # added to the first request of each endpoint (the warm-up)
        self.require_key: str | None = None
        self.hits = {"llm": 0, "stt": 0, "tts": 0}
        self.auth: list[str | None] = []
        self.port = 0
        self._loop = asyncio.new_event_loop()
        self._ready = threading.Event()
        self._stop: asyncio.Event | None = None
        self._thread = threading.Thread(target=self._run, daemon=True)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/v1"

    def start(self) -> None:
        self._thread.start()
        assert self._ready.wait(10)

    def close(self) -> None:
        assert self._stop is not None
        self._loop.call_soon_threadsafe(self._stop.set)
        self._thread.join(10)

    def _run(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._loop.run_until_complete(self._serve())

    async def _serve(self) -> None:
        self._stop = asyncio.Event()
        app = web.Application()
        app.router.add_post("/v1/chat/completions", self._llm)
        app.router.add_post("/v1/audio/transcriptions", self._stt)
        app.router.add_post("/v1/audio/speech", self._tts)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        self.port = runner.addresses[0][1]
        self._ready.set()
        await self._stop.wait()
        await runner.cleanup()

    def _gate(self, kind: str, request: web.Request) -> web.Response | None:
        auth = request.headers.get("Authorization")
        self.auth.append(auth)
        self.hits[kind] += 1
        if self.require_key and auth != f"Bearer {self.require_key}":
            return web.Response(status=401, text=f"bad key {auth}")
        return None

    async def _delay(self, kind: str) -> None:
        extra = self.cold_extra if self.hits[kind] == 1 else 0.0
        await asyncio.sleep(self.delays[kind] + extra)

    async def _llm(self, request: web.Request) -> web.StreamResponse:
        if (denied := self._gate("llm", request)) is not None:
            return denied
        resp = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await resp.prepare(request)
        await self._delay("llm")
        await resp.write(b'data: {"choices":[{"delta":{"content":"Hi"}}]}\n\n')
        await asyncio.sleep(0.02)
        await resp.write(b"data: [DONE]\n\n")
        return resp

    async def _stt(self, request: web.Request) -> web.Response:
        if (denied := self._gate("stt", request)) is not None:
            return denied
        await request.read()
        await self._delay("stt")
        return web.json_response({"text": ""})

    async def _tts(self, request: web.Request) -> web.StreamResponse:
        if (denied := self._gate("tts", request)) is not None:
            return denied
        await self._delay("tts")
        resp = web.StreamResponse(headers={"Content-Type": "audio/pcm"})
        await resp.prepare(request)
        await resp.write(b"\x00" * 4800)
        await asyncio.sleep(0.02)
        await resp.write(b"\x00" * 4800)
        return resp


@pytest.fixture
def servers() -> Iterator[tuple[FakeProvider, FakeProvider]]:
    fast = FakeProvider(llm=0.02, stt=0.02, tts=0.02)
    slow = FakeProvider(llm=0.25, stt=0.25, tts=0.25)
    fast.start()
    slow.start()
    yield fast, slow
    fast.close()
    slow.close()


def spec(name: str, p: FakeProvider, *, tts: bool = True) -> str:
    out = f"{name}:llm={p.url}|m-llm,stt={p.url}|m-stt"
    return out + (f",tts={p.url}|m-tts|v1" if tts else "")


def run(argv: list[str], env: dict[str, str] | None = None) -> int:
    return bench.main(argv, env if env is not None else {})


def table(md: str) -> dict[str, list[str]]:
    rows: dict[str, list[str]] = {}
    for line in md.splitlines():
        if line.startswith("| ") and "---" not in line:
            cells = [c.strip() for c in line.strip("|").split("|")]
            rows[cells[0]] = cells[1:]
    return rows


def median_ms(cell: str) -> int:
    """`min / median / max ms`, `median ms (p95 x)` or `value ms`."""
    text = cell.split(" ms")[0]
    return int(text.split(" / ")[1]) if " / " in text else int(text)


# --- end to end ------------------------------------------------------------------------------


def test_two_targets_table_follows_injected_delays(
    servers: tuple[FakeProvider, FakeProvider],
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    fast, slow = servers
    out, js = tmp_path / "t.md", tmp_path / "t.json"
    argv = ["--target", spec("fast", fast), "--target", spec("slow", slow), "--runs", "3"]
    assert run([*argv, "--output", str(out), "--json", str(js)]) == 0
    stdout = capsys.readouterr().out
    assert stdout == out.read_text()
    rows = table(stdout)
    for metric in ("LLM first token", "STT transcription time", "TTS first byte"):
        f, s = rows[metric]
        assert median_ms(f) < median_ms(s), metric
        assert median_ms(s) >= 200
    assert rows["LLM success"] == ["3/3", "3/3"]
    assert rows["Errors"] == ["none", "none"]
    assert "min / median / max" in stdout
    assert "indicatif" in stdout
    assert "1.5 s" in stdout and "3 s" in stdout
    assert rows["Brief target"][0].endswith("(local)")  # 127.0.0.1 counts as local
    assert "not a measurement" in stdout
    assert "Date: " in stdout and "UTC" in stdout and "httpx" in stdout
    raw = json.loads(js.read_text())
    assert [t["name"] for t in raw["targets"]] == ["fast", "slow"]
    assert raw["targets"][0]["endpoints"]["tts"]["runs"][0]["audio_bytes"] == 9600
    assert raw["targets"][0]["endpoints"]["tts"]["host"] == f"127.0.0.1:{fast.port}"


def test_warmup_excluded_and_counted_once(
    servers: tuple[FakeProvider, FakeProvider], tmp_path: Path
) -> None:
    fast, _ = servers
    fast.cold_extra = 0.6
    js = tmp_path / "t.json"
    assert run(["--target", spec("fast", fast), "--runs", "2", "--json", str(js)]) == 0
    assert fast.hits == {"llm": 3, "stt": 3, "tts": 3}  # 1 warm-up + 2 runs
    llm = json.loads(js.read_text())["targets"][0]["endpoints"]["llm"]
    assert llm["warmup"]["first_byte_ms"] >= 600
    assert len(llm["runs"]) == 2
    assert all(r["first_byte_ms"] < 400 for r in llm["runs"])


def test_single_run_shows_one_value(
    servers: tuple[FakeProvider, FakeProvider], capsys: pytest.CaptureFixture[str]
) -> None:
    fast, _ = servers
    assert run(["--target", spec("one", fast), "--runs", "1"]) == 0
    cell = table(capsys.readouterr().out)["LLM first token"][0]
    assert " / " not in cell and "p95" not in cell and cell.endswith(" ms")


def test_five_runs_show_median_and_p95(
    servers: tuple[FakeProvider, FakeProvider], capsys: pytest.CaptureFixture[str]
) -> None:
    fast, _ = servers
    assert run(["--target", spec("five", fast, tts=False), "--runs", "5"]) == 0
    stdout = capsys.readouterr().out
    assert "(p95 " in table(stdout)["LLM first token"][0]
    assert "TTS first byte" in stdout  # the row exists, the target has no tts endpoint
    assert table(stdout)["TTS first byte"] == ["not measured"]


def test_no_stt_no_tts_switches(
    servers: tuple[FakeProvider, FakeProvider], capsys: pytest.CaptureFixture[str]
) -> None:
    fast, _ = servers
    assert run(["--target", spec("a", fast), "--runs", "1", "--no-stt", "--no-tts"]) == 0
    stdout = capsys.readouterr().out
    rows = table(stdout)
    assert "STT transcription time" not in rows and "TTS first byte" not in rows
    assert "LLM first token" in rows
    assert fast.hits == {"llm": 2, "stt": 0, "tts": 0}
    assert "n/a (a component is missing)" in stdout


def test_failures_are_counted_and_table_still_produced(
    servers: tuple[FakeProvider, FakeProvider],
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    fast, slow = servers
    slow.require_key = KEY
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        dead = s.getsockname()[1]
    refused = f"gone:llm=http://127.0.0.1:{dead}/v1|m"
    js = tmp_path / "t.json"
    argv = ["--target", spec("fast", fast), "--target", spec("denied", slow), "--target", refused]
    assert run([*argv, "--runs", "2", "--json", str(js)]) == 0  # something succeeded
    rows = table(capsys.readouterr().out)
    assert "llm: 2x HTTP 401 Unauthorized" in rows["Errors"][1]
    assert "tts: 2x HTTP 401 Unauthorized" in rows["Errors"][1]
    assert rows["LLM success"] == ["2/2", "0/2", "0/2"]
    assert "connection failed" in rows["Errors"][2]
    assert rows["LLM first token"][1] == "n/a"
    assert "bad key" not in js.read_text()


def test_timeout_counted(
    servers: tuple[FakeProvider, FakeProvider], capsys: pytest.CaptureFixture[str]
) -> None:
    _, slow = servers
    slow.delays["llm"] = 2.0
    code = run(["--target", f"t:llm={slow.url}|m", "--runs", "1", "--timeout", "0.3"])
    assert code == 1  # every run failed, the table was still printed
    assert "llm: 1x timeout" in table(capsys.readouterr().out)["Errors"][0]


def test_key_is_sent_but_never_printed_or_stored(
    servers: tuple[FakeProvider, FakeProvider],
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    _, slow = servers
    slow.require_key = KEY
    out, js = tmp_path / "t.md", tmp_path / "t.json"
    argv = ["--target", spec("secure", slow), "--runs", "1", "--output", str(out)]
    assert run([*argv, "--json", str(js)], {"BENCH_SECURE_API_KEY": KEY}) == 0
    assert set(slow.auth) == {f"Bearer {KEY}"}
    captured = capsys.readouterr()
    for text in (captured.out, captured.err, out.read_text(), js.read_text()):
        assert KEY not in text


def test_per_kind_env_key_beats_shared_key() -> None:
    t = bench.parse_target_spec(
        "x-1:llm=https://api.example.test/v1|m",
        {"BENCH_X_1_LLM_API_KEY": "per-kind-val", "BENCH_X_1_API_KEY": "shared-val"},
    )
    endpoint = t.endpoints[bench.ProviderKind.LLM]
    assert endpoint.api_key == "per-kind-val"
    assert "per-kind-val" not in repr(endpoint)


def test_remote_without_key_warns() -> None:
    t = bench.parse_target_spec("cloud:llm=https://api.example.test/v1|m", {})
    assert "BENCH_CLOUD_LLM_API_KEY" in t.notes[0]
    assert "api.example.test" in t.notes[0]


# --- config and arguments --------------------------------------------------------------------


def test_config_file_json_and_profile_selection(
    servers: tuple[FakeProvider, FakeProvider],
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    fast, slow = servers
    cfg = tmp_path / "b.json"
    profiles = {
        "a": {"llm": {"base_url": fast.url, "model": "m"}},
        "b": {"llm": {"base_url": slow.url, "model": "m"}},
    }
    cfg.write_text(json.dumps({"profiles": profiles}))
    assert run(["--config", str(cfg), "--profile", "b", "--runs", "1", "--no-stt"]) == 0
    stdout = capsys.readouterr().out
    assert "| Metric | b |" in stdout


def test_config_file_toml(tmp_path: Path) -> None:
    cfg = tmp_path / "b.toml"
    cfg.write_text(
        '[profiles.loc.tts]\nbase_url = "http://localhost:8000/v1"\nmodel = "k"\nvoice = "v"\n'
    )
    targets = bench.parse_config_file(cfg, {})
    assert targets["loc"].endpoints[bench.ProviderKind.TTS].resolved.voice == "v"


def test_config_file_refuses_keys(tmp_path: Path) -> None:
    cfg = tmp_path / "b.json"
    llm = {"base_url": "http://x/v1", "model": "m", "api_key": KEY}
    cfg.write_text(json.dumps({"profiles": {"a": {"llm": llm}}}))
    with pytest.raises(bench.BenchError) as exc:
        bench.parse_config_file(cfg, {})
    assert KEY not in str(exc.value)
    assert "environment" in str(exc.value)


@pytest.mark.parametrize(
    "argv",
    [
        ["--runs", "0"],
        ["--runs", "abc"],
        ["--timeout", "0"],
        ["--timeout", "31"],
        ["--target", "nocolon"],
        ["--target", "a:llm=http://x/v1"],
        ["--target", "a:foo=http://x/v1|m"],
        ["--target", "a:tts=http://x/v1|m"],
        ["--target", "a:llm=ftp://x/v1|m"],
        ["--target", "current:llm=http://x/v1|m"],
        ["--target", "a b:llm=http://x/v1|m"],
        ["--target", "a:llm=http://x/v1|m", "--target", "A:llm=http://x/v1|m"],
        ["--profile", "p"],
        ["--config", "/nonexistent/b.json"],
        ["--bogus"],
    ],
)
def test_bad_arguments_give_message_and_exit_2(
    argv: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(argv) == 2
    err = capsys.readouterr().err
    assert err.startswith("error: ") and "Traceback" not in err


def test_url_with_credentials_is_refused_without_echo(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert run(["--target", f"a:llm=https://user:{KEY}@h.example.test/v1|m"]) == 2
    assert KEY not in capsys.readouterr().err


def test_unwritable_output_is_a_clear_error(
    servers: tuple[FakeProvider, FakeProvider],
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    fast, _ = servers
    blocker = tmp_path / "file"
    blocker.write_text("x")
    argv = ["--target", spec("a", fast), "--runs", "1", "--output", str(blocker / "o.md")]
    assert run(argv) == 2
    assert "cannot write" in capsys.readouterr().err


# --- current configuration -------------------------------------------------------------------

_ENV_NAMES = (
    "LLM_BASE_URL",
    "LLM_MODEL",
    "STT_BASE_URL",
    "STT_MODEL",
    "TTS_BASE_URL",
    "TTS_MODEL",
    "TTS_VOICE",
)


def test_current_target_reports_what_is_not_configured(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    for name in _ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path}/absent.db")
    monkeypatch.chdir(tmp_path)  # no .env here
    assert bench.main([], {}) == 2
    err = capsys.readouterr().err
    assert "llm not configured (missing model)" in err
    assert "stt not configured" in err and "tts not configured" in err
    assert "Traceback" not in err
    assert not (tmp_path / "absent.db").exists()  # a read never creates the database


def test_current_target_from_environment(
    servers: tuple[FakeProvider, FakeProvider],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    fast, _ = servers
    for name in _ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path}/absent.db")
    monkeypatch.setenv("LLM_BASE_URL", fast.url)
    monkeypatch.setenv("LLM_MODEL", "m")
    assert bench.main(["--runs", "1"], {}) == 0
    captured = capsys.readouterr()
    assert "| Metric | current |" in captured.out
    assert "stt not configured" in captured.err


# --- formatting units ------------------------------------------------------------------------


def test_stats_and_formatting_are_deterministic() -> None:
    assert bench.median([3, 1, 2]) == 2
    assert bench.median([1, 2, 3, 4]) == 2  # 2.5 rounds half to even
    assert bench.p95(list(range(1, 21))) == 19
    assert bench.format_stat([], 5) == "n/a"
    assert bench.format_stat([7], 5) == "7 ms"
    assert bench.format_stat([5, 1, 3], 3) == "1 / 3 / 5 ms"
    assert bench.format_stat([1, 2, 3, 4, 5], 5) == "3 ms (p95 5)"


def test_render_is_stable_and_escapes_cells() -> None:
    kind = bench.ProviderKind.LLM
    t = bench.Target("a")
    t.endpoints[kind] = bench.Endpoint(
        kind, bench.ResolvedProvider("https://h.example.test/v1", "m|x", None)
    )
    samples = [bench.Sample(True, 300, 100), bench.Sample(False, error="a|b")]
    results = {"a": {kind: bench.KindResult(samples=samples)}}
    when = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
    args: dict[str, Any] = {"runs": 2, "timeout_s": 30.0, "generated_at": when, "versions": "v"}
    first = bench.render_markdown([t], results, kinds=[kind], **args)
    assert first == bench.render_markdown([t], results, kinds=[kind], **args)
    assert "2026-01-02 03:04:05 UTC" in first
    assert "m/x" in first and "a/b" in first
    assert "| LLM success | 1/2 |" in first


async def test_current_target_admin_values_win_over_environment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from voicelab.core.db import create_engine, create_session_factory
    from voicelab.core.models import Base, ProviderConfig

    db = tmp_path / "app.db"
    engine = create_engine(f"sqlite+aiosqlite:///{db}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with create_session_factory(engine)() as session:
        session.add(
            ProviderConfig(kind="llm", preset="custom", base_url="http://admin.test/v1", model="am")
        )
        await session.commit()
    await engine.dispose()
    for name in _ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db}")
    monkeypatch.setenv("LLM_BASE_URL", "http://env.test/v1")
    monkeypatch.setenv("LLM_MODEL", "em")
    monkeypatch.setenv("STT_BASE_URL", "http://env.test/v1")
    monkeypatch.setenv("STT_MODEL", "stt-env")
    target = await bench.load_current_target()
    llm = target.endpoints[bench.ProviderKind.LLM].resolved
    stt = target.endpoints[bench.ProviderKind.STT].resolved
    assert (llm.base_url, llm.model) == ("http://admin.test/v1", "am")
    assert (stt.base_url, stt.model) == ("http://env.test/v1", "stt-env")
