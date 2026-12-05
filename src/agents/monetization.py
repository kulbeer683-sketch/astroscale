"""Monetization agent (agent 13): track the road to the YouTube Partner Program.

Targets: 1,000 subscribers and 4,000 watch hours (240,000 minutes) within
30 days of the first run. Computes what is left, the daily pace required,
and whether the channel is on track, behind or ahead. Saves a report to
``output/reports/`` on every run.

YPP warning: if today is after 2027-01-01, new applicants after
1 February 2027 face doubled thresholds (8,000 hours / 20M Shorts
views), so the report flags that the 30-day window matters even more.
"""

from __future__ import annotations

import json
import logging
from datetime import date, datetime, timedelta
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
    from src.utils import today_str as _today_str
except Exception:  # pragma: no cover
    try:
        from utils import today_str as _today_str
    except Exception:
        _today_str = None

if setup_logging is not None:
    try:
        logger = setup_logging(__name__)
    except Exception:
        logger = logging.getLogger(__name__)
else:
    logger = logging.getLogger(__name__)

SUBS_TARGET = 1000
WATCH_MINUTES_TARGET = 240000  # 4,000 hours
WINDOW_DAYS = 30
YPP_WARNING_DATE = date(2027, 1, 1)
YPP_WARNING_TEXT = (
    "YPP threshold warning: for new applicants after 1 Feb 2027 the "
    "YouTube Partner Program thresholds double to 8,000 watch hours "
    "(or 20M Shorts views in 90 days). Hit the current 1,000 subs + "
    "4,000 hours before that date if possible."
)


def _today() -> date:
    if _today_str is not None:
        try:
            return datetime.fromisoformat(str(_today_str())).date()
        except Exception:
            pass
    return date.today()


def _load_json(path: Path, default):
    try:
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        logger.warning("Could not read %s: %s", path, exc)
    return default


def _save_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


class MonetizationAgent:
    """Compute monetization progress, daily pace and YPP deadline risk."""

    def __init__(self, settings):
        self.settings = settings
        base = Path(getattr(settings, "base_dir", ".") or ".")
        data_dir = getattr(settings, "data_dir", None)
        output_dir = getattr(settings, "output_dir", None)
        self.data_dir = Path(data_dir) if data_dir else base / "data"
        self.reports_dir = (Path(output_dir) if output_dir else base / "output") / "reports"

    def run(self, ctx: dict) -> dict:
        ctx = dict(ctx or {})
        state_path = self.data_dir / "state.json"
        state = _load_json(state_path, {})
        if not isinstance(state, dict):
            state = {}

        subs = int(state.get("subscribers", state.get("subs", 0)) or 0)
        watch_minutes = float(
            state.get("total_watch_minutes", state.get("watch_minutes", 0)) or 0
        )
        # Live ctx values override stale state when present.
        if ctx.get("subscribers") is not None:
            subs = int(ctx["subscribers"])
        if ctx.get("total_watch_minutes") is not None:
            watch_minutes = float(ctx["total_watch_minutes"])

        today = _today()
        first_run_raw = state.get("first_run_date")
        first_run = None
        if first_run_raw:
            try:
                first_run = datetime.fromisoformat(str(first_run_raw)).date()
            except ValueError:
                first_run = None
        if first_run is None:
            first_run = today
            state["first_run_date"] = first_run.isoformat()
            _save_json(state_path, state)

        elapsed_days = max((today - first_run).days, 0)
        days_left = max(WINDOW_DAYS - elapsed_days, 0)
        divisor = max(days_left, 1)

        subs_remaining = max(SUBS_TARGET - subs, 0)
        watch_remaining = max(WATCH_MINUTES_TARGET - watch_minutes, 0.0)
        daily_subs_needed = round(subs_remaining / divisor, 1)
        daily_minutes_needed = round(watch_remaining / divisor, 1)

        if elapsed_days <= 0:
            pace = "on_track"
            projected_subs = subs
            projected_minutes = watch_minutes
        else:
            subs_rate = subs / elapsed_days
            minutes_rate = watch_minutes / elapsed_days
            projected_subs = subs + subs_rate * days_left
            projected_minutes = watch_minutes + minutes_rate * days_left
            if projected_subs >= SUBS_TARGET * 1.1 and projected_minutes >= WATCH_MINUTES_TARGET * 1.1:
                pace = "ahead"
            elif projected_subs >= SUBS_TARGET and projected_minutes >= WATCH_MINUTES_TARGET:
                pace = "on_track"
            else:
                pace = "behind"

        on_track = pace in ("on_track", "ahead")
        ypp_deadline_warning = YPP_WARNING_TEXT if today > YPP_WARNING_DATE else None
        if ypp_deadline_warning:
            logger.warning(ypp_deadline_warning)

        result = {
            "subs": subs,
            "subs_remaining": subs_remaining,
            "watch_minutes": round(watch_minutes, 1),
            "watch_minutes_remaining": round(watch_remaining, 1),
            "watch_hours": round(watch_minutes / 60.0, 1),
            "watch_hours_remaining": round(watch_remaining / 60.0, 1),
            "daily_subs_needed": daily_subs_needed,
            "daily_minutes_needed": daily_minutes_needed,
            "days_left": days_left,
            "elapsed_days": elapsed_days,
            "first_run_date": first_run.isoformat(),
            "deadline": (first_run + timedelta(days=WINDOW_DAYS)).isoformat(),
            "pace": pace,
            "on_track": on_track,
            "projected_subs": round(projected_subs, 1),
            "projected_watch_minutes": round(projected_minutes, 1),
            "ypp_deadline_warning": ypp_deadline_warning,
        }
        ctx["monetization"] = result

        report_path = self.reports_dir / "monetization_{}.json".format(today.isoformat())
        _save_json(report_path, result)
        logger.info(
            "Monetization: %d/%d subs, %.0f/%.0f watch minutes, %d days left, pace=%s.",
            subs, SUBS_TARGET, watch_minutes, WATCH_MINUTES_TARGET, days_left, pace,
        )
        return ctx
