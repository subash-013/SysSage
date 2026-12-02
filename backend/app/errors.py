"""Application error types mapped onto the unified error schema (SPEC 10.8)."""

from __future__ import annotations


class AppError(Exception):
    """Base error carrying an API error code and HTTP status."""

    code = "internal_error"
    status_code = 500
    default_message = "Something went wrong on the server."

    def __init__(self, message: str | None = None) -> None:
        self.message = message or self.default_message
        super().__init__(self.message)


class AppValidationError(AppError):
    code = "validation_error"
    status_code = 422
    default_message = "The request was not valid."


class SessionNotFoundError(AppError):
    code = "session_not_found"
    status_code = 404
    default_message = "That conversation does not exist."


class LlmUnavailableError(AppError):
    code = "llm_unavailable"
    status_code = 503
    default_message = "Could not reach the local model."


class LlmTimeoutError(AppError):
    code = "llm_timeout"
    status_code = 504
    default_message = "The local model took too long to respond."


class LlmRequestError(AppError):
    """The model server rejected the request (e.g. the model lacks tool support)."""

    code = "llm_unavailable"
    status_code = 503
    default_message = "The local model rejected the request."


class DbUnavailableError(AppError):
    code = "db_unavailable"
    status_code = 503
    default_message = "The database is not available."


class StartupError(Exception):
    """A configuration or provisioning failure that must stop the process with a clear message."""
