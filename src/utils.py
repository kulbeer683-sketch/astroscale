"""Shared utilities for the Autopilot YouTuber pipeline.

Every helper here is dependency-free (stdlib only) so any agent or the
orchestrator can import it without pulling in an optional AI / video
library. Secrets are never logged raw: use :func:`mask_secret` and
:func:`redact_secrets` before anything reaches a log line or a report.
"""

from __future__ import annotations

import functools
import json
import logging
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional, TypeVar
from zoneinfo import ZoneInfo

__all__ = [
    "setup_logging",
    "retry",
    "safe_filename",
    "now_in_timezone",
    "today_str",
    "load_json",
    "save_json",
    "ensure_dir",
    "redact_secrets",
    "mask_secret",
    "seconds_to_hms",
    "clamp",
]

F = TypeVar("F", bound=Callable[..., Any])

# Looks like an API key / token: long runs of letters/digits with the
# usual key separators, or a bearer-style token. Used by redact_secrets.
_SECRET_LIKE = re.compile(
    r"(?i)(?:api[_-]?key|token|secret|password|bearer)\s*[:=]\s*"
    r"['\"]?([A-Za-z0-9_\-\.]{8,})['\"]?"
)
_LONG_TOKEN = re.compile(r"\b[A-Za-z0-9_\-]{32,}\b")
_SK_FILENAME = re.compile(r"[^A-Za-z0-9._\- ]+")


def setup_logging(name: str = "autopilot-youtuber") -> logging.Logger:
    """Return a logger writing ``LEVEL: name: message`` to stderr.

    Handlers are added only once per logger name, so repeated calls from
    many agents do not duplicate log lines.
    """
    logger = logging.getLogger(name)
    if not logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(
            logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
        )
        logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False
    return logger


def retry(max_attempts: int = 3, delay: float = 2.0) -> Callable[[F], F]:
    """Retry a function on exception, with linear back-off.

    ``delay`` is multiplied by the attempt number (2s, 4s, 6s, ...).
    The final exception is re-raised so the orchestrator can record the
    failure instead of silently swallowing it.
    """

    def decorator(func: F) -> F:
        @functools.wraps(func)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            last_error: Optional[BaseException] = None
            attempts = max(1, int(max_attempts))
            for attempt in range(1, attempts + 1):
                try:
                    return func(*args, **kwargs)
                except Exception as exc:  # noqa: BLE001 - retry then re-raise
                    last_error = exc
                    if attempt >= attempts:
                        break
                    wait = float(delay) * attempt
                    logging.getLogger(func.__module__).warning(
                        "%s failed (attempt %d/%d): %s — retrying in %.1fs",
                        func.__name__,
                        attempt,
                        attempts,
                        redact_secrets(str(exc)),
                        wait,
                    )
                    time.sleep(wait)
            assert last_error is not None
            raise last_error

        return wrapper  # type: ignore[return-value]

    return decorator


def safe_filename(text: str, max_len: int = 120) -> str:
    """Turn arbitrary text into a safe file stem (no dirs, no odd chars).

    Keeps letters, digits, spaces, dots, hyphens and underscores; collapses
    repeated separators; falls back to ``"untitled"`` for empty input; and
    caps the length at ``max_len`` so long video titles cannot break
    filesystems. ``max_len`` is optional — ``safe_filename(text)`` uses 120.
    """
    cleaned = _SK_FILENAME.sub("-", (text or "").strip())
    cleaned = re.sub(r"[-_ ]+", "-", cleaned).strip("-._ ")
    cleaned = cleaned[: max(1, int(max_len))] or "untitled"
    return cleaned


def now_in_timezone(tz_name: str = "UTC") -> datetime:
    """Current time as an aware datetime in ``tz_name``.

    Falls back to UTC for an unknown / empty timezone name instead of
    crashing the run.
    """
    try:
        tz = ZoneInfo(tz_name or "UTC")
    except Exception:
        tz = ZoneInfo("UTC")
    return datetime.now(tz)


def today_str(tz_name: str = "UTC") -> str:
    """Today's date as ``YYYY-MM-DD`` in ``tz_name`` (UTC if omitted)."""
    return now_in_timezone(tz_name).strftime("%Y-%m-%d")


def load_json(path: str | Path, default: Any = None) -> Any:
    """Load JSON from ``path``; return ``default`` if missing / invalid.

    A corrupt state file must never kill a run — the caller gets the
    default and the warning goes to the log.
    """
    path = Path(path)
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001 - corrupt file -> default
        logging.getLogger(__name__).warning(
            "Could not load JSON from %s: %s", path, redact_secrets(str(exc))
        )
        return default


def save_json(path: str | Path, data: Any) -> Path:
    """Write ``data`` as pretty JSON (UTF-8), creating parent dirs."""
    path = Path(path)
    ensure_dir(path.parent)
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return path


def ensure_dir(path: str | Path) -> Path:
    """Create ``path`` (and parents) if needed and return it as a Path."""
    path = Path(path)
    path.mkdir(parents=True, exist_ok=True)
    return path


def mask_secret(value: Any) -> str:
    """Mask a secret for logs: ``sk-abc...xyz`` -> ``sk-a********yz``.

    Empty / missing values become ``"<missing>"``; short values are fully
    starred except the first character, so length is never leaked exactly.
    """
    if value is None:
        return "<missing>"
    text = str(value)
    if not text:
        return "<missing>"
    if len(text) <= 4:
        return text[0] + "***"
    return f"{text[:4]}{'*' * 8}{text[-2:]}"


def redact_secrets(text: str) -> str:
    """Mask anything in ``text`` that looks like a key/token value.

    Handles ``key = <value>`` / ``token: <value>`` pairs and bare long
    tokens (32+ chars). Short words and ordinary text pass through
    unchanged. Never raises: on any error the original text is returned
    with long tokens still masked by the fallback below.
    """
    if not text:
        return text
    try:
        redacted = _SECRET_LIKE.sub(
            lambda m: m.group(0).replace(m.group(1), "***REDACTED***"), text
        )
        redacted = _LONG_TOKEN.sub("***REDACTED***", redacted)
        return redacted
    except Exception:
        return _LONG_TOKEN.sub("***REDACTED***", text)


def seconds_to_hms(seconds: float | int) -> str:
    """Format seconds as ``H:MM:SS`` (or ``M:SS`` when under an hour)."""
    total = max(0, int(seconds))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def clamp(value: float | int, lo: float | int, hi: float | int) -> float | int:
    """Clamp ``value`` into ``[lo, hi]`` (swaps bounds if reversed)."""
    if lo > hi:
        lo, hi = hi, lo
    return max(lo, min(hi, value))
