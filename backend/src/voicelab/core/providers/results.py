"""Outcome of a real provider test (T-024) and the tolerant reader of `last_test`."""

from __future__ import annotations

import math
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator


class ProviderTestResult(BaseModel):
    """Result of one real probe. Stored as `model_dump(mode="json")` in `last_test`."""

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "ok": True,
                    "latency_ms": 420,
                    "first_byte_ms": 180,
                    "at": "2026-01-01T10:00:00Z",
                    "error": None,
                    "detail": "api key present",
                }
            ]
        }
    )

    ok: bool
    latency_ms: int | None = Field(
        default=None, description="Total duration of the probe in milliseconds (rounded)."
    )
    first_byte_ms: int | None = Field(
        default=None,
        description="Time to first token (llm) or first audio byte (tts); null when not measured.",
    )
    at: datetime | None = Field(default=None, description="UTC time of the test.")
    error: str | None = Field(
        default=None, description="Sanitised reason (status code and short phrase), never a body."
    )
    detail: str | None = Field(default=None, description="Informational note (not an error).")

    @field_validator("latency_ms", "first_byte_ms", mode="before")
    @classmethod
    def _round_float(cls, value: Any) -> Any:
        """Accept int or float (rounded); anything else is left to normal validation."""
        if isinstance(value, float) and math.isfinite(value):
            return round(value)
        return value


_FIELDS = ("ok", "latency_ms", "first_byte_ms", "at", "error", "detail")


def parse_last_test(raw: object) -> ProviderTestResult | None:
    """Read a stored `last_test`; anything unexpected (non-dict, bad types) reads as None."""
    if not isinstance(raw, dict) or not raw:
        return None
    try:
        return ProviderTestResult.model_validate({k: raw.get(k) for k in _FIELDS})
    except (ValidationError, ValueError, TypeError):
        return None
