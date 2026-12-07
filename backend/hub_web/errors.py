"""Normalised error envelope for the DDEV Hub web API.

Every error response carries the same JSON body::

    {"error": {"code": "web.not_found", "message": "not found", "params": {}}}

``code`` is the stable key the frontend translates; ``message`` is an English
fallback; ``params`` holds interpolation values. No internal detail (stack
trace, SQL, secret) is ever placed in the body.
"""

from __future__ import annotations

from collections.abc import Mapping

from fastapi.responses import JSONResponse

# Stable error codes mapped to their HTTP status (SPECS §7.5).
UNAUTHORIZED = "web.unauthorized"
INVALID_CREDENTIALS = "web.invalid_credentials"
FORBIDDEN = "web.forbidden"
NOT_FOUND = "web.not_found"
CONFLICT = "web.conflict"
VALIDATION_ERROR = "web.validation_error"
RATE_LIMITED = "web.rate_limited"
CSRF_INVALID = "web.csrf_invalid"
AGENT_UNAVAILABLE = "web.agent_unavailable"
INTERNAL_ERROR = "web.internal_error"
NOT_READY = "web.not_ready"
METHOD_NOT_ALLOWED = "web.method_not_allowed"
HTTP_ERROR = "web.http_error"


class ApiError(Exception):
    """An error that maps directly to the normalised HTTP envelope."""

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        params: Mapping[str, object] | None = None,
        *,
        retryable: bool = False,
    ) -> None:
        self.status_code = status_code
        self.code = code
        self.message = message
        self.params: dict[str, object] = dict(params) if params is not None else {}
        self.retryable = retryable
        super().__init__(message)

    def payload(self) -> dict[str, object]:
        """Return the JSON body for this error."""
        return {
            "error": {
                "code": self.code,
                "message": self.message,
                "params": dict(self.params),
            }
        }


def error_response(
    status: int,
    code: str,
    message: str,
    params: Mapping[str, object] | None = None,
) -> JSONResponse:
    """Build a ``JSONResponse`` carrying the normalised error envelope."""
    return JSONResponse(
        status_code=status,
        content={
            "error": {
                "code": code,
                "message": message,
                "params": dict(params) if params is not None else {},
            }
        },
        headers={"Content-Type": "application/json"},
    )
