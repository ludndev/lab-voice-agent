"""Export (or check) `openapi.json` at the repository root.

Usage (from anywhere):
    uv --directory backend run python ../scripts/export_openapi.py           # write the file
    uv --directory backend run python ../scripts/export_openapi.py --check   # fail if stale

The app is built with fixed in-code settings: no `.env`, no secret, no database, no network.
`create_app` does not touch the database before the lifespan runs, and the lifespan is never
started here. The output is deterministic (sorted keys, 2-space indent, trailing newline).
"""

from __future__ import annotations

import argparse
import difflib
import json
import sys
from pathlib import Path
from typing import Any

from voicelab.api.main import create_app
from voicelab.core.config import Settings

OPENAPI_PATH = Path(__file__).resolve().parent.parent / "openapi.json"
MAX_DIFF_LINES = 60


def build_schema() -> dict[str, Any]:
    settings = Settings(
        _env_file=None,  # pyright: ignore[reportCallIssue]
        app_env="test",
        database_url="sqlite+aiosqlite:///:memory:",
    )
    return create_app(settings).openapi()


def render(schema: dict[str, Any]) -> str:
    return json.dumps(schema, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def check(path: Path, expected: str) -> int:
    if not path.is_file():
        print(f"{path.name} is missing. Run `make openapi` and commit it.", file=sys.stderr)
        return 1
    current = path.read_text(encoding="utf-8")
    if current == expected:
        print(f"{path.name} is up to date.")
        return 0
    diff = list(
        difflib.unified_diff(
            current.splitlines(),
            expected.splitlines(),
            fromfile=f"{path.name} (committed)",
            tofile=f"{path.name} (generated)",
            lineterm="",
        )
    )
    print(
        f"{path.name} is stale. Run `make openapi` (or `make regen`) and commit it.",
        file=sys.stderr,
    )
    print("\n".join(diff[:MAX_DIFF_LINES]), file=sys.stderr)
    if len(diff) > MAX_DIFF_LINES:
        print(f"... {len(diff) - MAX_DIFF_LINES} more diff lines", file=sys.stderr)
    return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--check", action="store_true", help="fail if openapi.json is stale")
    parser.add_argument("--output", type=Path, default=OPENAPI_PATH, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    content = render(build_schema())
    if args.check:
        return check(args.output, content)
    args.output.write_text(content, encoding="utf-8", newline="\n")
    print(f"wrote {args.output.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
