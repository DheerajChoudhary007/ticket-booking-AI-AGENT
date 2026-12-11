"""Domain errors mapped to HTTP responses in one place (see main.py)."""


class AppError(Exception):
    status_code = 500
    code = "internal_error"

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class LLMNotConfiguredError(AppError):
    status_code = 503
    code = "llm_not_configured"


class LLMTimeoutError(AppError):
    status_code = 504
    code = "llm_timeout"


class LLMError(AppError):
    status_code = 502
    code = "llm_error"


class LLMUnavailableError(AppError):
    status_code = 503
    code = "llm_unavailable"


class SessionNotFoundError(AppError):
    status_code = 404
    code = "session_not_found"


class BookingNotFoundError(AppError):
    status_code = 404
    code = "booking_not_found"


class SessionConflictError(AppError):
    """Another request changed this session between our read and our write."""

    status_code = 409
    code = "session_conflict"


class DatabaseError(AppError):
    status_code = 503
    code = "database_error"


class LLMRateLimitError(AppError):
    status_code = 429
    code = "llm_rate_limited"


class ToolUnavailableError(AppError):
    """The travel tool server could not be reached (not running, crashed, or closed)."""

    status_code = 503
    code = "tool_unavailable"


class ToolTimeoutError(AppError):
    status_code = 504
    code = "tool_timeout"


class ToolExecutionError(AppError):
    """The tool server answered, but with a protocol-level failure."""

    status_code = 502
    code = "tool_error"


class ToolResponseError(ToolExecutionError):
    """The tool server's answer was not in the agreed format, so it is not trusted."""

    code = "tool_bad_response"
