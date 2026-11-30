"""Domain errors of the core. Each carries a stable `code` (same naming convention as
`api.errors.ErrorCode`); the API layer maps them to problem+json responses (T-031).

This module must not import FastAPI: `core` knows nothing about HTTP.
"""

from __future__ import annotations


class DomainError(Exception):
    """Base class. `code` is stable and machine-readable; the message is for humans and logs."""

    code: str = "domain_error"
    default_message: str = "Domain error."

    def __init__(self, message: str | None = None) -> None:
        super().__init__(message or self.default_message)
        self.message = message or self.default_message


class CallNotFound(DomainError):
    code = "call_not_found"
    default_message = "Call not found."


class InvalidTransition(DomainError):
    code = "invalid_transition"
    default_message = "This call status change is not allowed."

    def __init__(self, from_status: str | None, to_status: str) -> None:
        super().__init__(f"Cannot move a call from {from_status!r} to {to_status!r}.")
        self.from_status = from_status
        self.to_status = to_status


class JoinKeyError(DomainError):
    """Base of the join key failures. The API answers all of them with HTTP 410."""

    code = "join_key_invalid"


class JoinKeyInvalid(JoinKeyError):
    code = "join_key_invalid"
    default_message = "Join key is not valid."


class JoinKeyExpired(JoinKeyError):
    code = "join_key_expired"
    default_message = "Join key has expired."


class JoinKeyUsed(JoinKeyError):
    code = "join_key_used"
    default_message = "Join key was already used."


class UnknownChannel(DomainError):
    code = "unknown_channel"
    default_message = "Unknown channel."


class UserNotAllowed(DomainError):
    code = "user_not_allowed"
    default_message = "This user may not start calls."


class ChannelFailed(DomainError):
    """A channel adapter call failed. `retryable` marks transient failures (rate limit, outage,
    timeout) as opposed to permanent ones (bad credentials, missing scope). The message only
    ever carries a non-secret reason such as a platform error code."""

    code = "channel_failed"
    default_message = "The channel could not register the call."

    def __init__(self, message: str | None = None, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.retryable = retryable


class RoomFailed(DomainError):
    code = "room_failed"
    default_message = "The media room could not be prepared."


class DispatchFailed(DomainError):
    """The agent could not be dispatched. The message only carries a non-secret reason."""

    code = "dispatch_failed"
    default_message = "The voice agent could not be dispatched."
