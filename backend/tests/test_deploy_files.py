"""Static checks of the deploy files (no Docker needed)."""

from pathlib import Path

DEPLOY = Path(__file__).resolve().parents[2] / "deploy"


def _config_lines(name: str) -> list[str]:
    lines = (DEPLOY / name).read_text().splitlines()
    return [line for line in lines if line.strip() and not line.lstrip().startswith("#")]


def test_host_livekit_config_only_differs_by_webhook_url() -> None:
    api = _config_lines("livekit.yaml")
    host = _config_lines("livekit.host.yaml")
    assert len(api) == len(host)
    diff = [(a, h) for a, h in zip(api, host, strict=True) if a != h]
    assert diff == [
        (
            "    - http://api:8000/webhooks/livekit",
            "    - http://host.docker.internal:8000/webhooks/livekit",
        )
    ]


def test_compose_has_no_env_file_and_passes_no_proxy_variable() -> None:
    lines = (DEPLOY / "docker-compose.yml").read_text().splitlines()
    code = [line for line in lines if not line.lstrip().startswith("#")]
    text = "\n".join(code).lower()
    assert "env_file" not in text
    assert "https_proxy" not in text
    assert "http_proxy" not in text


def test_api_image_copies_the_pnpm_workspace_file_before_the_frozen_install() -> None:
    # The lockfile records the `overrides` declared in admin/pnpm-workspace.yaml: without that
    # file in the build stage, `pnpm install --frozen-lockfile` fails (LOCKFILE_CONFIG_MISMATCH).
    lines = _config_lines("Dockerfile.api")
    copy = next(i for i, line in enumerate(lines) if line.startswith("COPY admin/package.json"))
    install = next(i for i, line in enumerate(lines) if "pnpm install --frozen-lockfile" in line)
    assert "admin/pnpm-workspace.yaml" in lines[copy]
    assert "admin/pnpm-lock.yaml" in lines[copy]
    assert copy < install
