import json
import logging
import uuid

HEADER_REQUEST_ID = "X-Request-ID"
_MAX_REQUEST_ID_LENGTH = 128
_KNOWN_PATHS = frozenset(
    {
        "/internal/search",
        "/internal/answer",
        "/healthz",
        "/readyz",
        "/metrics",
    }
)


def resolve_request_id(value: str | None) -> str:
    """Validate an incoming request ID or return a fresh UUID v4."""
    if value is not None:
        trimmed = value.strip()
        if _is_valid_request_id(trimmed):
            return trimmed
    return str(uuid.uuid4())


def _is_valid_request_id(value: str) -> bool:
    if not (1 <= len(value) <= _MAX_REQUEST_ID_LENGTH):
        return False
    return all(0x21 <= ord(ch) <= 0x7E for ch in value)


def normalize_path(path: str) -> str:
    """Map raw request paths to low-cardinality labels."""
    if path in _KNOWN_PATHS:
        return path
    return "other"


def emit_http_log(
    logger: logging.Logger,
    *,
    request_id: str,
    method: str,
    path: str,
    status: int,
    duration_ms: float,
) -> None:
    """Emit a single-line JSON HTTP request log record."""
    payload = {
        "event": "http_request",
        "request_id": request_id,
        "method": method,
        "path": path,
        "status": status,
        "duration_ms": round(max(0.0, duration_ms), 3),
    }
    logger.info(json.dumps(payload, separators=(",", ":")))
