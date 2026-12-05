"""Best-time agent (agent 14): when to publish.

Defaults (US Eastern, the audience timezone):
* Long videos: 12:00 ET on weekdays, 10:00 ET on weekends.
* Shorts: 12:00, 17:00 and 20:00 ET.

After 7 days of history in ``data/state.json``, the long-form time
shifts towards the hour with the best CTR / most views in the analytics
history, clamped to 09:00-15:00 ET so it never drifts into dead hours.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from pathlib import Path

try:
    from config.settings import Settings
except Exception:  # pragma: no cover - settings provided by a sibling module
    Settings = None

try:
    from src.utils import setup_logging
except Exception:  # pragma: no cover
    try:
        from utils import setup_logging
    except Exception:
        setup_logging = None

try:
    from src.utils import now_in_timezone as _now_in_timezone
except Exception:  # pragma: no cover
    try:
        from utils import now_in_timezone as _now_in_timezone
    except Exception:
        _now_in_timezone = None

if setup_logging is not None:
    try:
        logger = setup_logging(__name__)
    except Exception:
        logger = logging.getLogger(__name__)
else:
    logger = logging.getLogger(__name__)

DEFAULT_LONG_WEEKDAY = "12:00"
DEFAULT_LONG_WEEKEND = "10:00"
DEFAULT_SHORTS_TIMES = ["12:00", "17:00", "20:00"]
LEARN_MIN_DAYS = 7
LEARN_MIN_HOUR = 9
LEARN_MAX_HOUR = 15


def _now(settings):
    tz_name = getattr(settings, "timezone", None) if settings else None
    if _now_in_timezone is not None and tz_name:
        try:
            return _now_in_timezone(tz_name)
        except Exception:
            pass
    if tz_name:
        try:
            from zoneinfo import ZoneInfo

            return datetime.now(ZoneInfo(tz_name))
        except Exception:
            pass
    return datetime.now()


def _hour_from_entry(entry: dict):
    """Extract the publish hour (ET) from a history entry, or None."""
    for key in ("hour_et", "hour", "publish_hour_et"):
        value = entry.get(key)
        if value is not None:
            try:
                hour = int(value)
                if 0 <= hour <= 23:
                    return hour
            except (TypeError, ValueError):
                continue
    published = entry.get("published_at") or entry.get("date") or ""
    try:
        parsed = datetime.fromisoformat(str(published).replace("Z", "+00:00"))
        return parsed.hour
    except (ValueError, TypeError):
        return None


class BestTimeAgent:
    """Pick today's publish times, learning from history after 7 days."""

    def __init__(self, settings):
        self.settings = settings
        base = Path(getattr(settings, "base_dir", ".") or ".")
        data_dir = getattr(settings, "data_dir", None)
        self.data_dir = Path(data_dir) if data_dir else base / "data"

    def run(self, ctx: dict) -> dict:
        ctx = dict(ctx or {})
        now = _now(self.settings)
        is_weekend = now.weekday() >= 5
        long_time = DEFAULT_LONG_WEEKEND if is_weekend else DEFAULT_LONG_WEEKDAY
        shorts_times = list(DEFAULT_SHORTS_TIMES)
        learned = False
        reason = (
            "Weekend default (10:00 ET)." if is_weekend
            else "Weekday default (12:00 ET)."
        )

        state_path = self.data_dir / "state.json"
        history = []
        try:
            if state_path.exists():
                state = json.loads(state_path.read_text(encoding="utf-8"))
                if isinstance(state, dict):
                    history = [h for h in state.get("history", []) if isinstance(h, dict)]
        except Exception as exc:
            logger.warning("Could not read history for best-time learning: %s", exc)

        if len(history) >= LEARN_MIN_DAYS:
            per_hour = {}
            for entry in history:
                hour = _hour_from_entry(entry)
                if hour is None:
                    continue
                views = float(entry.get("views", 0) or 0)
                ctr = float(entry.get("ctr", 0) or 0)
                score = views * (1.0 + ctr / 100.0)
                per_hour[hour] = per_hour.get(hour, 0.0) + score
            if per_hour:
                best_hour = max(per_hour, key=lambda h: per_hour[h])
                clamped = max(LEARN_MIN_HOUR, min(LEARN_MAX_HOUR, best_hour))
                long_time = "{:02d}:00".format(clamped)
                learned = True
                if clamped != best_hour:
                    reason = (
                        "Learned from {} days of history: best hour was {:02d}:00, "
                        "clamped to the 09:00-15:00 ET window.".format(len(history), best_hour)
                    )
                else:
                    reason = (
                        "Learned from {} days of history: {:02d}:00 ET has the "
                        "best views/CTR so far.".format(len(history), clamped)
                    )

        ctx["best_time"] = {
            "long_time_et": long_time,
            "shorts_times_et": shorts_times,
            "learned": learned,
            "reason": reason,
            "weekday": now.strftime("%A"),
        }
        logger.info("Best publish time: long %s ET, Shorts %s (%s)", long_time, shorts_times, reason)
        return ctx
