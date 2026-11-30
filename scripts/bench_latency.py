"""Latency benchmark (T-062): LLM first token, STT transcription time, TTS first byte.

Run it with `make bench`, or `uv --directory backend run python ../scripts/bench_latency.py`.
It reuses the bounded probes of `voicelab.core.providers.probe` (same requests, same caps, same
sanitised errors) and only adds repetition, statistics and a Markdown table.

  --target NAME:llm=URL|MODEL,stt=URL|MODEL,tts=URL|MODEL|VOICE   one inline target (repeatable)
  --config FILE      JSON or TOML file with named profiles (see docs/bench.md); `--profile NAME`
                     selects some of them (default: all)
  --current          also measure the configuration the app resolves (admin values over the
                     environment over the preset defaults); it is the default target when no
                     --target, --config or --profile is given
  --runs N           measured runs per endpoint (default 5), after one warm-up run that is excluded
  --timeout S        per-run cap in seconds, at most 30 (the probe's own cap)
  --output PATH      Markdown file; --json PATH raw results; --no-stt / --no-tts skip a kind

API keys come only from the environment: `BENCH_<NAME>_<KIND>_API_KEY` or `BENCH_<NAME>_API_KEY`
for a named target (`<NAME>` upper-cased, `-` becomes `_`), `LLM_API_KEY`, `STT_API_KEY` and
`TTS_API_KEY` for the current configuration. A key is never printed, written or stored; only host
names appear in the outputs. The numbers are indicative (see the header of the table).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import platform
import re
import sys
import tomllib
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from importlib import metadata
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from voicelab.core.config import Settings, SettingsError, get_settings
from voicelab.core.models import AgentProfile, ProviderConfig, ProviderKind
from voicelab.core.providers.probe import (
    TOTAL_TIMEOUT_S,
    ProbeBusy,
    probe_provider,
)
from voicelab.core.providers.resolve import (
    DEFAULT_LANGUAGE,
    ResolvedProvider,
    has_forbidden_chars,
    is_local_url,
    normalize_base_url,
    normalize_language,
    resolve_provider,
)
from voicelab.core.providers.results import ProviderTestResult

DEFAULT_RUNS = 5
MAX_RUNS = 100
CURRENT_NAME = "current"
KINDS = (ProviderKind.LLM, ProviderKind.STT, ProviderKind.TTS)
# From the build brief, section 6: end of speech to first agent sound.
TARGET_CLOUD_MS = 1500
TARGET_LOCAL_MS = 3000
# Below this many runs the table shows min / median / max; from here on median and p95.
# Statistics by number of successful samples: min / median / max below 5, median and max from 5,
# median and p95 from 20 (a p95 over fewer samples is just the maximum).
MINMAX_BELOW = 5
P95_MIN_SAMPLES = 20
_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,31}$")
_BYTES_RE = re.compile(r"(\d+) audio byte")


class BenchError(Exception):
    """A configuration or usage error with a message safe to print (never a value)."""


@dataclass(frozen=True)
class Endpoint:
    kind: ProviderKind
    resolved: ResolvedProvider
    api_key: str | None = field(default=None, repr=False)


@dataclass
class Target:
    name: str
    endpoints: dict[ProviderKind, Endpoint] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    def is_local(self) -> bool:
        urls = [e.resolved.base_url for e in self.endpoints.values() if e.resolved.base_url]
        return bool(urls) and all(is_local_url(u) for u in urls)


@dataclass
class Sample:
    ok: bool
    total_ms: int | None = None
    first_byte_ms: int | None = None
    audio_bytes: int | None = None
    error: str | None = None


@dataclass
class KindResult:
    warmup: Sample | None = None
    samples: list[Sample] = field(default_factory=list)


Results = dict[str, dict[ProviderKind, KindResult]]


# --- configuration ---------------------------------------------------------------------------


def _host(base_url: str | None) -> str:
    """`host[:port]` only: never a path, a query or credentials."""
    if not base_url:
        return "-"
    parts = urlsplit(base_url)
    host = parts.hostname or "-"
    if ":" in host:
        host = f"[{host}]"
    return f"{host}:{parts.port}" if parts.port else host


def _env_prefix(name: str) -> str:
    return "BENCH_" + name.upper().replace("-", "_")


def _check_name(name: str) -> str:
    if not _NAME_RE.match(name):
        raise BenchError(
            "invalid target name: use a letter then letters, digits, '_' or '-' (32 characters max)"
        )
    if name.lower() == CURRENT_NAME:
        raise BenchError(f"the name '{CURRENT_NAME}' is reserved for the resolved configuration")
    return name


def _make_endpoint(
    name: str,
    kind: ProviderKind,
    base_url: str,
    model: str,
    voice: str | None,
    env: Mapping[str, str],
) -> Endpoint:
    try:
        url = normalize_base_url(base_url)
    except ValueError as exc:  # messages of normalize_base_url never contain the value
        raise BenchError(f"target '{name}', {kind.value}: {exc}") from None
    if url is None:
        raise BenchError(f"target '{name}', {kind.value}: base_url is empty")
    model = model.strip()
    if not model or has_forbidden_chars(model):
        raise BenchError(f"target '{name}', {kind.value}: model is empty or has control characters")
    if kind is ProviderKind.TTS:
        voice = (voice or "").strip()
        if not voice or has_forbidden_chars(voice):
            raise BenchError(
                f"target '{name}', tts: voice is required (empty or has control characters)"
            )
    else:
        voice = None
    prefix = _env_prefix(name)
    key = env.get(f"{prefix}_{kind.value.upper()}_API_KEY") or env.get(f"{prefix}_API_KEY") or None
    return Endpoint(kind, ResolvedProvider(url, model, voice), key)


def _finish_target(target: Target) -> Target:
    for kind, endpoint in target.endpoints.items():
        url = endpoint.resolved.base_url
        # Same rule as the agent factory: a real key never goes over plain http to a non-local host.
        if (
            url
            and endpoint.api_key
            and not is_local_url(url)
            and urlsplit(url).scheme.lower() != "https"
        ):
            raise BenchError(
                f"target '{target.name}', {kind.value}: refusing to send an API key over plain "
                f"http to a non-local host ({_host(url)}); use https, a private address or a "
                "name with a local suffix"
            )
        if url and endpoint.api_key is None and not is_local_url(url):
            prefix = _env_prefix(target.name)
            target.notes.append(
                f"no API key for {kind.value} ({_host(url)}): set "
                f"{prefix}_{kind.value.upper()}_API_KEY or {prefix}_API_KEY; "
                "requests are sent without Authorization"
            )
    return target


def parse_target_spec(spec: str, env: Mapping[str, str]) -> Target:
    """`NAME:llm=URL|MODEL,stt=URL|MODEL,tts=URL|MODEL|VOICE` (every part optional)."""
    name, sep, rest = spec.partition(":")
    name = _check_name(name.strip())
    if not sep or not rest.strip():
        raise BenchError(f"target '{name}': give at least one of llm=, stt=, tts=")
    target = Target(name)
    for part in rest.split(","):
        key, eq, value = part.strip().partition("=")
        key = key.strip().lower()
        if not eq or key not in {k.value for k in KINDS}:
            raise BenchError(f"target '{name}': expected llm=, stt= or tts=, in 'kind=URL|MODEL'")
        kind = ProviderKind(key)
        if kind in target.endpoints:
            raise BenchError(f"target '{name}': {key} given twice")
        fields = [f.strip() for f in value.split("|")]
        expected = 3 if kind is ProviderKind.TTS else 2
        if len(fields) != expected:
            shape = "URL|MODEL|VOICE" if kind is ProviderKind.TTS else "URL|MODEL"
            raise BenchError(f"target '{name}': {key} must be {key}={shape}")
        voice = fields[2] if kind is ProviderKind.TTS else None
        target.endpoints[kind] = _make_endpoint(name, kind, fields[0], fields[1], voice, env)
    return _finish_target(target)


_SECRET_KEY_RE = re.compile(
    r"key|token|secret|passw|authorization|credential|bearer|cookie", re.IGNORECASE
)
_KIND_FIELDS = frozenset({"base_url", "model", "voice"})


def _reject_secret_fields(node: Any, *, profile_names: bool = False) -> None:
    """Refuse a key-like field name anywhere in the file (any nesting level, any case). Profile
    names (the keys directly under `profiles`) are not field names. Nothing is echoed."""
    if isinstance(node, dict):
        for name, child in node.items():
            if _SECRET_KEY_RE.search(str(name)) and not profile_names:
                raise BenchError(
                    "the --config file has a field that looks like a secret: keys are read "
                    "from the environment (BENCH_<NAME>_<KIND>_API_KEY), never from the file"
                )
            _reject_secret_fields(
                child, profile_names=str(name) == "profiles" and not profile_names
            )
    elif isinstance(node, list):
        for child in node:
            _reject_secret_fields(child)


def _text(value: Any, where: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise BenchError(f"{where} must be a text value")
    return value


def parse_config_file(path: Path, env: Mapping[str, str]) -> dict[str, Target]:
    """JSON or TOML: `{"profiles": {"name": {"llm": {"base_url": ..., "model": ...}, "tts": ...}}}`.

    Key-like field names are refused at any level: keys come from the environment only."""
    try:
        raw = path.read_bytes()
        data: Any = (
            tomllib.loads(raw.decode("utf-8"))
            if path.suffix.lower() == ".toml"
            else json.loads(raw)
        )
    except OSError:
        raise BenchError("cannot read the --config file") from None
    except (ValueError, UnicodeDecodeError):  # JSONDecodeError and TOMLDecodeError are ValueError
        raise BenchError("the --config file is not valid JSON or TOML") from None
    _reject_secret_fields(data)
    if not isinstance(data, dict) or set(data) != {"profiles"}:
        raise BenchError("the --config file must be an object with only a 'profiles' field")
    profiles = data["profiles"]
    if not isinstance(profiles, dict) or not profiles:
        raise BenchError("the --config file needs a non-empty 'profiles' object")
    targets: dict[str, Target] = {}
    for raw_name, body in profiles.items():
        name = _check_name(str(raw_name))
        if not isinstance(body, dict) or not body:
            raise BenchError(f"profile '{name}': expected an object with llm, stt or tts")
        target = Target(name)
        for key, value in body.items():
            if key not in {k.value for k in KINDS}:
                raise BenchError(f"profile '{name}': unknown field (expected llm, stt or tts)")
            where = f"profile '{name}', {key}"
            if not isinstance(value, dict) or set(value) - _KIND_FIELDS:
                raise BenchError(f"{where}: expected an object with base_url, model, voice only")
            kind = ProviderKind(key)
            target.endpoints[kind] = _make_endpoint(
                name,
                kind,
                _text(value.get("base_url"), f"{where}: base_url") or "",
                _text(value.get("model"), f"{where}: model") or "",
                _text(value.get("voice"), f"{where}: voice"),
                env,
            )
        targets[name] = _finish_target(target)
    return targets


def build_current_target(
    settings: Settings, rows: Mapping[str, ProviderConfig], language: str = "fr"
) -> Target:
    """The configuration the app uses: admin value, else environment, else preset default."""
    target = Target(CURRENT_NAME)
    keys = {
        ProviderKind.LLM: settings.llm_api_key,
        ProviderKind.STT: settings.stt_api_key,
        ProviderKind.TTS: settings.tts_api_key,
    }
    for kind in KINDS:
        resolved = resolve_provider(kind, rows.get(kind.value), settings, language)
        missing = [
            label
            for label, value in (("base_url", resolved.base_url), ("model", resolved.model))
            + ((("voice", resolved.voice),) if kind is ProviderKind.TTS else ())
            if not value
        ]
        if missing:
            target.notes.append(
                f"{kind.value} not configured (missing {', '.join(missing)}): not measured; "
                "set it in the admin page or in the environment (docs/providers.md)"
            )
            continue
        key = keys[kind].get_secret_value() or None
        target.endpoints[kind] = Endpoint(kind, resolved, key)
    return _finish_target(target)


def _read_only_url(url: str) -> str | None:
    """SQLite: a read-only URI (`mode=ro`) of an existing, non-empty file; None when there is
    nothing to read (missing, empty or in-memory): the bench never creates or grows a database.
    Other backends: the URL as is."""
    from sqlalchemy.engine import make_url

    parsed = make_url(url)
    if parsed.get_backend_name() != "sqlite":
        return url
    database = parsed.database
    if not database or database == ":memory:":
        return None
    path = Path(database).resolve()
    if not path.is_file() or path.stat().st_size == 0:
        return None
    return f"sqlite+aiosqlite:///file:{quote(path.as_posix())}?mode=ro&uri=true"


async def _load_rows(settings: Settings) -> tuple[dict[str, ProviderConfig], str, str | None]:
    """The `provider_config` rows, the agent language, and a note when the database is not
    usable (then: no rows, `fr`). Read-only: nothing is written, created or migrated."""
    from sqlalchemy import select
    from sqlalchemy.ext.asyncio import create_async_engine

    fallback = "using the environment and the preset defaults"
    url = _read_only_url(settings.get_database_url())
    if url is None:
        return {}, DEFAULT_LANGUAGE, f"no database found: {fallback}"
    engine = create_async_engine(url)
    try:
        async with AsyncSession(engine) as session:
            found = (await session.execute(select(ProviderConfig))).scalars().all()
            profile = await session.get(AgentProfile, "default")
            language = normalize_language(profile.language if profile else None)
        return {row.kind: row for row in found}, language, None
    except Exception:
        return {}, DEFAULT_LANGUAGE, f"database not readable: {fallback}"
    finally:
        await engine.dispose()


async def load_current_target() -> Target:
    get_settings.cache_clear()  # read the environment as it is now
    try:
        settings = get_settings()
    except SettingsError as exc:  # field names and messages only, never values
        raise BenchError(f"{exc}; fix the environment (.env) first") from None
    rows, language, note = await _load_rows(settings)
    target = build_current_target(settings, rows, language)
    if note:
        target.notes.insert(0, note)
    return target


# --- measurement -----------------------------------------------------------------------------


def _to_sample(result: ProviderTestResult) -> Sample:
    found = _BYTES_RE.search(result.detail or "")
    return Sample(
        ok=result.ok,
        total_ms=result.latency_ms if result.ok else None,
        first_byte_ms=result.first_byte_ms if result.ok else None,
        audio_bytes=int(found.group(1)) if found and result.ok else None,
        error=result.error,
    )


async def run_once(client: httpx.AsyncClient, endpoint: Endpoint, timeout_s: float) -> Sample:
    try:
        async with asyncio.timeout(timeout_s):
            result = await probe_provider(
                endpoint.kind, endpoint.resolved, endpoint.api_key, client=client
            )
    except TimeoutError:
        return Sample(ok=False, error="timeout")
    except ProbeBusy:
        return Sample(ok=False, error="probe busy")
    return _to_sample(result)


async def measure(
    targets: Sequence[Target],
    *,
    runs: int,
    timeout_s: float,
    kinds: Sequence[ProviderKind] = KINDS,
    progress: Any = None,
    results: Results | None = None,
) -> Results:
    """One warm-up run (kept apart), then `runs` measured runs per endpoint, sequentially:
    the probes allow one run per kind at a time, and parallel runs would disturb the timings."""
    # `results` is filled as it goes, so an interrupted run keeps what was measured so far.
    results = {} if results is None else results
    # trust_env=False: proxy variables must neither receive the key nor change the timings.
    async with httpx.AsyncClient(follow_redirects=False, trust_env=False) as client:
        for target in targets:
            per_kind: dict[ProviderKind, KindResult] = results.setdefault(target.name, {})
            for kind in kinds:
                endpoint = target.endpoints.get(kind)
                if endpoint is None:
                    continue
                if progress:
                    progress(f"{target.name}: {kind.value} ({runs} run(s) + 1 warm-up)")
                kr = per_kind.setdefault(kind, KindResult())
                kr.warmup = await run_once(client, endpoint, timeout_s)
                for _ in range(runs):
                    kr.samples.append(await run_once(client, endpoint, timeout_s))
    return results


# --- statistics and Markdown -----------------------------------------------------------------


def median(values: Sequence[int]) -> int:
    ordered = sorted(values)
    mid = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[mid]
    return (ordered[mid - 1] + ordered[mid] + 1) // 2  # half up (integers)


def p95(values: Sequence[int]) -> int:
    ordered = sorted(values)
    return ordered[max(0, math.ceil(0.95 * len(ordered)) - 1)]


def format_stat(values: Sequence[int], unit: str = " ms") -> str:
    """By number of successful samples: one value; `min / median / max` below 5; `median (max x)`
    from 5; `median (p95 x)` from 20 (below that a p95 is the maximum, so it is called one)."""
    n = len(values)
    if n == 0:
        return "n/a"
    if n == 1:
        return f"{values[0]}{unit}"
    if n < MINMAX_BELOW:
        return f"{min(values)} / {median(values)} / {max(values)}{unit}"
    if n < P95_MIN_SAMPLES:
        return f"{median(values)}{unit} (max {max(values)})"
    return f"{median(values)}{unit} (p95 {p95(values)})"


def _values(kr: KindResult | None, attr: str) -> list[int]:
    if kr is None:
        return []
    return [v for s in kr.samples if s.ok and (v := getattr(s, attr)) is not None]


def _cell(text: str) -> str:
    return text.replace("|", "/").replace("\n", " ")


def estimate_ms(per_kind: Mapping[ProviderKind, KindResult]) -> int | None:
    """STT time + LLM first token + TTS first byte, medians; None when a part is missing."""
    parts = [
        _values(per_kind.get(ProviderKind.STT), "total_ms"),
        _values(per_kind.get(ProviderKind.LLM), "first_byte_ms"),
        _values(per_kind.get(ProviderKind.TTS), "first_byte_ms"),
    ]
    if not all(parts):
        return None
    return sum(median(p) for p in parts)


def _errors(per_kind: Mapping[ProviderKind, KindResult]) -> str:
    counts: Counter[tuple[str, str]] = Counter()
    for kind, kr in per_kind.items():
        for s in kr.samples:
            if not s.ok:
                counts[(kind.value, s.error or "error")] += 1
    if not counts:
        return "none"
    return "; ".join(f"{k}: {n}x {e}" for (k, e), n in sorted(counts.items()))


def tool_versions() -> str:
    def version(name: str) -> str:
        try:
            return metadata.version(name)
        except metadata.PackageNotFoundError:
            return "?"

    return f"python {platform.python_version()}, httpx {version('httpx')}"


def render_markdown(
    targets: Sequence[Target],
    results: Results,
    *,
    runs: int,
    timeout_s: float,
    generated_at: datetime,
    kinds: Sequence[ProviderKind] = KINDS,
    versions: str | None = None,
    interrupted: bool = False,
) -> str:
    stamp = generated_at.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S UTC")
    lines = [
        "# Latency benchmark: LLM, STT, TTS",
        "",
        "> Indicative figures (indicatif): small sample, synthetic STT input, measured from one "
        "machine. Not a quality benchmark.",
        "",
        f"- Date: {stamp}",
        f"- Tool: scripts/bench_latency.py; {versions or tool_versions()}",
        f"- Runs per metric: {runs} measured, after 1 warm-up run excluded; timeout "
        f"{timeout_s:g} s per run",
        "- Cells, in milliseconds, by number of successful samples: one value; "
        "min / median / max below 5; median (max) from 5; median (p95) from 20",
        *(["- INTERRUPTED: partial results, fewer runs than requested"] if interrupted else []),
        f"- Brief targets (end of speech to first agent sound): {TARGET_CLOUD_MS / 1000:g} s at "
        f"most in cloud-start, {TARGET_LOCAL_MS / 1000:g} s at most in local",
        "",
    ]
    names = [t.name for t in targets]
    head = "| Metric | " + " | ".join(_cell(n) for n in names) + " |"
    rule = "| --- | " + " | ".join("---" for _ in names) + " |"
    rows: list[tuple[str, list[str]]] = []

    def per_target(fn: Any) -> list[str]:
        return [_cell(fn(t, results.get(t.name, {}))) for t in targets]

    def endpoints(t: Target, _pk: Mapping[ProviderKind, KindResult]) -> str:
        shown = [
            f"{k.value} {_host(e.resolved.base_url)} ({e.resolved.model})"
            for k, e in t.endpoints.items()
            if k in kinds
        ]
        return "<br>".join(shown) or "none"

    rows.append(("Endpoints", per_target(endpoints)))

    def stat(kind: ProviderKind, attr: str, unit: str = " ms") -> Any:
        def inner(_t: Target, pk: Mapping[ProviderKind, KindResult]) -> str:
            kr = pk.get(kind)
            return "not measured" if kr is None else format_stat(_values(kr, attr), unit)

        return inner

    def ratio(kind: ProviderKind) -> Any:
        def inner(_t: Target, pk: Mapping[ProviderKind, KindResult]) -> str:
            kr = pk.get(kind)
            if kr is None:
                return "not measured"
            return f"{sum(s.ok for s in kr.samples)}/{len(kr.samples)}"

        return inner

    if ProviderKind.LLM in kinds:
        rows.append(("LLM first token", per_target(stat(ProviderKind.LLM, "first_byte_ms"))))
        rows.append(("LLM total", per_target(stat(ProviderKind.LLM, "total_ms"))))
        rows.append(("LLM success", per_target(ratio(ProviderKind.LLM))))
    if ProviderKind.STT in kinds:
        rows.append(("STT transcription time", per_target(stat(ProviderKind.STT, "total_ms"))))
        rows.append(("STT success", per_target(ratio(ProviderKind.STT))))
    if ProviderKind.TTS in kinds:
        rows.append(("TTS first byte", per_target(stat(ProviderKind.TTS, "first_byte_ms"))))
        rows.append(("TTS total", per_target(stat(ProviderKind.TTS, "total_ms"))))
        rows.append(("TTS audio bytes", per_target(stat(ProviderKind.TTS, "audio_bytes", " B"))))
        rows.append(("TTS success", per_target(ratio(ProviderKind.TTS))))
    rows.append(("Errors", per_target(lambda _t, pk: _errors(pk))))

    def est(_t: Target, pk: Mapping[ProviderKind, KindResult]) -> str:
        value = estimate_ms(pk)
        return "n/a (a component is missing)" if value is None else f"{value} ms"

    def goal(t: Target, _pk: Mapping[ProviderKind, KindResult]) -> str:
        if t.is_local():
            return f"{TARGET_LOCAL_MS} ms (local)"
        return f"{TARGET_CLOUD_MS} ms (cloud)"

    def verdict(t: Target, pk: Mapping[ProviderKind, KindResult]) -> str:
        value = estimate_ms(pk)
        if value is None:
            return "n/a"
        limit = TARGET_LOCAL_MS if t.is_local() else TARGET_CLOUD_MS
        return "below target" if value <= limit else "above target"

    rows.append(("Estimate: STT + LLM first token + TTS first byte (medians)", per_target(est)))
    rows.append(("Brief target", per_target(goal)))
    rows.append(("Estimate against target", per_target(verdict)))

    lines += [head, rule]
    lines += [f"| {label} | " + " | ".join(cells) + " |" for label, cells in rows]
    lines += [
        "",
        "The estimate is a sum of medians, not a measurement of a call: it leaves out "
        "end-of-speech detection, the network between the caller and the agent, audio "
        "playback and the real length of an utterance. The STT input is a synthetic tone, "
        "so the STT time is only indicative.",
    ]
    notes = [(t.name, n) for t in targets for n in t.notes]
    if notes:
        lines += ["", "## Notes", ""]
        lines += [f"- {name}: {note}" for name, note in notes]
    return "\n".join(lines) + "\n"


def build_json(
    targets: Sequence[Target],
    results: Results,
    *,
    runs: int,
    timeout_s: float,
    generated_at: datetime,
    versions: str | None = None,
    interrupted: bool = False,
) -> dict[str, Any]:
    """Raw results; no key, no URL (host and model only)."""

    def sample(s: Sample | None) -> dict[str, Any] | None:
        if s is None:
            return None
        return {
            "ok": s.ok,
            "total_ms": s.total_ms,
            "first_byte_ms": s.first_byte_ms,
            "audio_bytes": s.audio_bytes,
            "error": s.error,
        }

    out_targets: list[dict[str, Any]] = []
    for t in targets:
        kinds_out: dict[str, Any] = {}
        for kind, kr in results.get(t.name, {}).items():
            e = t.endpoints[kind]
            kinds_out[kind.value] = {
                "host": _host(e.resolved.base_url),
                "model": e.resolved.model,
                "voice": e.resolved.voice,
                "warmup": sample(kr.warmup),
                "runs": [sample(s) for s in kr.samples],
            }
        out_targets.append(
            {
                "name": t.name,
                "local": t.is_local(),
                "estimate_ms": estimate_ms(results.get(t.name, {})),
                "endpoints": kinds_out,
                "notes": t.notes,
            }
        )
    return {
        "generated_at": generated_at.astimezone(UTC).isoformat(),
        "tool": versions or tool_versions(),
        "runs": runs,
        "timeout_s": timeout_s,
        "indicative": True,
        "interrupted": interrupted,
        "targets": out_targets,
    }


# --- CLI -------------------------------------------------------------------------------------


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> Any:  # argparse prints its own usage and exits 2
        raise BenchError(message)


def build_parser() -> argparse.ArgumentParser:
    p = _Parser(
        prog="bench_latency.py",
        description="Measure LLM first token, STT time and TTS first byte, and print a "
        "Markdown comparison table. Keys come from the environment only.",
        epilog="Targets: NAME:llm=URL|MODEL,stt=URL|MODEL,tts=URL|MODEL|VOICE. Keys: "
        "BENCH_<NAME>_<KIND>_API_KEY or BENCH_<NAME>_API_KEY; current: LLM_API_KEY, STT_API_KEY, "
        "TTS_API_KEY. See docs/bench.md.",
    )
    p.add_argument("--target", action="append", default=[], metavar="SPEC", help="inline target")
    p.add_argument("--config", type=Path, metavar="FILE", help="JSON or TOML file of profiles")
    p.add_argument(
        "--profile", action="append", default=[], metavar="NAME", help="profile of --config"
    )
    p.add_argument("--current", action="store_true", help="also measure the resolved configuration")
    p.add_argument("--runs", type=int, default=DEFAULT_RUNS, help="measured runs (default 5)")
    p.add_argument("--timeout", type=float, default=TOTAL_TIMEOUT_S, help="seconds per run (<= 30)")
    p.add_argument(
        "--base-dir",
        type=Path,
        metavar="DIR",
        help="directory that relative --config, --output and --json paths resolve against "
        "(default: the current directory; `make bench` passes the directory make was run from)",
    )
    p.add_argument("--output", type=Path, metavar="PATH", help="write the Markdown table")
    p.add_argument("--json", type=Path, metavar="PATH", dest="json_path", help="write raw results")
    p.add_argument("--no-stt", action="store_true", help="skip the STT measurement")
    p.add_argument("--no-tts", action="store_true", help="skip the TTS measurement")
    return p


async def _select_targets(args: argparse.Namespace, env: Mapping[str, str]) -> list[Target]:
    targets: list[Target] = []
    seen: set[str] = set()

    def add(t: Target) -> None:
        marker = _env_prefix(t.name)
        if marker in seen:
            raise BenchError(f"target '{t.name}' is defined twice")
        seen.add(marker)
        targets.append(t)

    if args.profile and not args.config:
        raise BenchError("--profile needs --config")
    if args.config:
        profiles = parse_config_file(args.config, env)
        wanted = args.profile or list(profiles)
        for name in wanted:
            if name not in profiles:
                raise BenchError(f"profile '{name[:32]}' not found in the --config file")
            add(profiles[name])
    for spec in args.target:
        add(parse_target_spec(spec, env))
    if args.current or not targets:
        add(await load_current_target())
    return targets


def _resolve_paths(args: argparse.Namespace) -> None:
    base = (args.base_dir or Path.cwd()).resolve()
    if not base.is_dir():
        raise BenchError("--base-dir is not a directory")
    for attr in ("config", "output", "json_path"):
        value = getattr(args, attr)
        if value is not None:
            setattr(args, attr, base / value)  # an absolute path stays as it is


def _validate(args: argparse.Namespace) -> None:
    if not 1 <= args.runs <= MAX_RUNS:
        raise BenchError(f"--runs must be between 1 and {MAX_RUNS}")
    if not (0 < args.timeout <= TOTAL_TIMEOUT_S):
        raise BenchError(f"--timeout must be above 0 and at most {TOTAL_TIMEOUT_S:g} seconds")


def _write(path: Path, text: str) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    except OSError:
        raise BenchError("cannot write an output file (check the path)") from None


def _say(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


def main(argv: Sequence[str] | None = None, env: Mapping[str, str] | None = None) -> int:
    environ = os.environ if env is None else env
    try:
        args = build_parser().parse_args(argv)
        _validate(args)
        _resolve_paths(args)
        targets = asyncio.run(_select_targets(args, environ))
    except BenchError as exc:
        _say(f"error: {exc}")
        return 2
    kinds = [k for k in KINDS if not (k is ProviderKind.STT and args.no_stt)]
    kinds = [k for k in kinds if not (k is ProviderKind.TTS and args.no_tts)]
    for t in targets:
        for note in t.notes:
            _say(f"note: {t.name}: {note}")
    if not any(k in t.endpoints for t in targets for k in kinds):
        _say("error: nothing to measure: no endpoint is configured (see the notes above)")
        return 2

    results: Results = {}
    interrupted = False
    try:
        asyncio.run(
            measure(
                targets,
                runs=args.runs,
                timeout_s=args.timeout,
                kinds=kinds,
                progress=_say,
                results=results,
            )
        )
    except KeyboardInterrupt:
        interrupted = True
        _say("interrupted: writing the partial results")
    now = datetime.now(UTC)
    markdown = render_markdown(
        targets,
        results,
        runs=args.runs,
        timeout_s=args.timeout,
        generated_at=now,
        kinds=kinds,
        interrupted=interrupted,
    )
    print(markdown, end="")
    try:
        if args.output:
            _write(args.output, markdown)
        if args.json_path:
            raw = build_json(
                targets,
                results,
                runs=args.runs,
                timeout_s=args.timeout,
                generated_at=now,
                interrupted=interrupted,
            )
            _write(args.json_path, json.dumps(raw, indent=2, sort_keys=True) + "\n")
    except BenchError as exc:
        _say(f"error: {exc}")
        return 2
    if interrupted:
        return 130
    succeeded = any(s.ok for pk in results.values() for kr in pk.values() for s in kr.samples)
    if not succeeded:
        _say("error: every measured run failed (see the Errors row)")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
