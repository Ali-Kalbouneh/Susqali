"""Defense-in-depth redaction for structured diagnostic fields.

Never pass arbitrary raw responses or exceptions to a logger. Key-based redaction
does not reliably discover secrets embedded in otherwise innocuous prose.
"""

from collections.abc import Mapping

REDACTED = "[REDACTED]"
_SENSITIVE = ("authorization", "cookie", "secret", "password", "passphrase", "token", "key")


def redact(value: object) -> object:
    """Return a new structure, removing values under credential-related keys."""
    if isinstance(value, Mapping):
        return {
            str(key): REDACTED if _sensitive(str(key)) else redact(item)
            for key, item in value.items()
        }
    if isinstance(value, (tuple, list)):
        return [redact(item) for item in value]
    if value is None or isinstance(value, (str, int, bool)):
        return value
    # Unknown objects may have credential-bearing __repr__ implementations.
    return "[UNSUPPORTED]"


def _sensitive(key: str) -> bool:
    normalized = key.casefold().replace("-", "").replace("_", "")
    return any(part in normalized for part in _SENSITIVE)
