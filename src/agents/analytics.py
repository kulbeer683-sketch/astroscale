"""Analytics agent (agent 12): learn from performance, improve one thing.

Reads YouTube Analytics when credentials exist; otherwise simulates from
the local state file (``data/state.json``) and the last report. Compares
the latest video against the median of the last 10 videos, analyses
retention dips/spikes, logs exactly ONE improvement for the next video,
and appends it to ``data/learnings.json`` (top 10 by score, entries older
than 90 days expire).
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
    from src.retention import analyse_retention as _analyse_retention
except Exception:  # pragma: no cover
    try:
        from retention import analyse_retention as _analyse_retention
    except Exception:
        _analyse_retention = None

if setup_logging is not None:
    try:
        logger = setup_logging(__name__)
    except Exception:
        logger = logging.getLogger(__name__)
else:
    logger = logging.getLogger(__name__)

LEARNINGS_MAX = 10
LEARNINGS_MAX_AGE_DAYS = 90
HISTORY_WINDOW = 10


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


def _median(values) -> float:
    numbers = sorted(float(v) for v in values if v is not None)
    if not numbers:
        return 0.0
    mid = len(numbers) // 2
    if len(numbers) % 2:
        return numbers[mid]
    return (numbers[mid - 1] + numbers[mid]) / 2.0


def _parse_date(value):
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).date()
    except ValueError:
        return None


class AnalyticsAgent:
    """Compare the latest video to the last-10 median and pick one lesson."""

    def __init__(self, settings):
        self.settings = settings
        base = Path(getattr(settings, "base_dir", ".") or ".")
        data_dir = getattr(settings, "data_dir", None)
        self.data_dir = Path(data_dir) if data_dir else base / "data"
        self.state_path = self.data_dir / "state.json"
        self.learnings_path = self.data_dir / "learnings.json"

    # -- state -------------------------------------------------------------
    def _load_state(self) -> dict:
        state = _load_json(self.state_path, {})
        if not isinstance(state, dict):
            return {}
        state.setdefault("history", [])
        return state

    # -- live analytics ------------------------------------------------------
    def _live_metrics(self, state: dict):
        """Query YouTube Analytics; return None on any failure."""
        try:
            from googleapiclient.discovery import build
            from googleapiclient.errors import HttpError
        except Exception:
            logger.warning("google-api-python-client is not installed; using simulated analytics.")
            return None
        try:
            from src.agents.uploader import _build_credentials
        except Exception:
            try:
                from agents.uploader import _build_credentials
            except Exception:
                _build_credentials = None
        if _build_credentials is None:
            return None
        credentials = _build_credentials(self.settings)
        if credentials is None:
            return None
        try:
            end = date.today()
            start = end - timedelta(days=28)
            analytics = build("youtubeAnalytics", "v2", credentials=credentials)
            response = analytics.reports().query(
                ids="channel==MINE",
                startDate=start.isoformat(),
                endDate=end.isoformat(),
                metrics="views,estimatedMinutesWatched,averageViewDuration,subscribersGained",
                dimensions="day",
                sort="-day",
                maxResults=1,
            ).execute()
            rows = response.get("rows", [])
            if not rows:
                return None
            headers = [h["name"] for h in response.get("columnHeaders", [])]
            row = dict(zip(headers, rows[0]))
            views = float(row.get("views", 0) or 0)
            watch_minutes = float(row.get("estimatedMinutesWatched", 0) or 0)
            avd_sec = float(row.get("averageViewDuration", 0) or 0)
            subs = int(row.get("subscribersGained", 0) or 0)
            return {
                "views": views,
                "watch_minutes": watch_minutes,
                "avd_sec": avd_sec,
                "subs_gained": subs,
                "ctr": None,
                "simulated": False,
            }
        except Exception as exc:
            logger.warning("YouTube Analytics query failed, simulating: %s", exc)
            return None

    # -- simulation ----------------------------------------------------------
    def _simulated_metrics(self, state: dict) -> dict:
        history = state.get("history", [])
        last = history[-1] if history else {}
        if isinstance(last, dict) and last:
            return {
                "views": float(last.get("views", 0) or 0),
                "watch_minutes": float(last.get("watch_minutes", 0) or 0),
                "avd_sec": float(last.get("avd_sec", 0) or 0),
                "subs_gained": int(last.get("subs_gained", 0) or 0),
                "ctr": float(last.get("ctr", 0) or 0) or None,
                "simulated": True,
            }
        return {
            "views": 0.0,
            "watch_minutes": 0.0,
            "avd_sec": 0.0,
            "subs_gained": 0,
            "ctr": None,
            "simulated": True,
        }

    # -- improvement ---------------------------------------------------------
    def _pick_improvement(self, metrics: dict, median_ctr: float, median_avp: float,
                          retention_analysis: dict) -> tuple:
        """Return (improvement_text, score). Score = size of the gap."""
        dips = retention_analysis.get("dips", []) if retention_analysis else []
        ctr = metrics.get("ctr")
        avp = metrics.get("avp_pct", 0.0)
        if dips:
            worst = max(dips, key=lambda d: d["drop_pct"])
            return (
                "Fix the retention dip at {}s (down {}pts): add a re-hook, "
                "a visual change or a new open loop 10 seconds before it.".format(
                    worst["sec"], worst["drop_pct"]
                ),
                float(worst["drop_pct"]) * 2.0,
            )
        if ctr is not None and median_ctr > 0 and ctr < median_ctr:
            gap = median_ctr - ctr
            return (
                "CTR {:.1f}% is below the {:.1f}% median: test a bolder thumbnail "
                "hero object and a title with a number or an extreme verb.".format(ctr, median_ctr),
                gap * 10.0,
            )
        if median_avp > 0 and avp < median_avp:
            gap = median_avp - avp
            return (
                "Average view percentage {:.0f}% is below the {:.0f}% median: "
                "tighten the first 60 seconds and cut any slow setup.".format(avp, median_avp),
                gap,
            )
        if avp < 40:
            return (
                "Average view percentage is only {:.0f}%: open with the payoff "
                "in the first 5 seconds and re-hook every 3 minutes.".format(avp),
                40.0 - avp,
            )
        return (
            "Hold the winning pattern: same hook structure, same thumbnail style, "
            "one notch bolder on the title.",
            1.0,
        )

    def _record_learning(self, improvement: str, score: float) -> list:
        learnings = _load_json(self.learnings_path, [])
        if not isinstance(learnings, list):
            learnings = []
        today = date.today()
        cutoff = today - timedelta(days=LEARNINGS_MAX_AGE_DAYS)
        learnings = [
            entry for entry in learnings
            if isinstance(entry, dict)
            and (_parse_date(entry.get("date")) or today) >= cutoff
        ]
        learnings.append(
            {"date": today.isoformat(), "improvement": improvement, "score": float(score)}
        )
        learnings.sort(key=lambda entry: float(entry.get("score", 0) or 0), reverse=True)
        learnings = learnings[:LEARNINGS_MAX]
        _save_json(self.learnings_path, learnings)
        return learnings

    # -- run -------------------------------------------------------------------
    def run(self, ctx: dict) -> dict:
        ctx = dict(ctx or {})
        state = self._load_state()
        history = [h for h in state.get("history", []) if isinstance(h, dict)][-HISTORY_WINDOW:]

        metrics = self._live_metrics(state)
        if metrics is None:
            metrics = self._simulated_metrics(state)

        target_seconds = max(self.settings.video_length_min * 60, 1) if self.settings else 540
        avd_sec = float(metrics.get("avd_sec", 0) or 0)
        avp_pct = round(100.0 * avd_sec / target_seconds, 1) if avd_sec else 0.0
        ctr = metrics.get("ctr")
        if ctr is None:
            ctr = float(ctx.get("ctr", 0) or 0) or 4.0
        ctr = round(float(ctr), 2)

        median_ctr = round(_median([h.get("ctr") for h in history]), 2)
        median_avp = round(_median([h.get("avp_pct") for h in history]), 1)

        retention_points = ctx.get("retention_points") or state.get("retention_points") or []
        retention_analysis = {}
        if _analyse_retention is not None:
            try:
                retention_analysis = _analyse_retention(retention_points)
            except Exception as exc:
                logger.warning("Retention analysis failed: %s", exc)
        retention_map = {30: avp_pct, 60: avp_pct, 180: avp_pct, 360: avp_pct}
        if retention_points:
            ordered = sorted(
                (p for p in retention_points if isinstance(p, dict)),
                key=lambda p: p.get("sec", 0),
            )
            for mark in (30, 60, 180, 360):
                at_or_before = [p for p in ordered if p.get("sec", 0) <= mark]
                if at_or_before:
                    retention_map[mark] = float(at_or_before[-1].get("pct", avp_pct))

        improvement, score = self._pick_improvement(
            {"ctr": ctr, "avp_pct": avp_pct}, median_ctr, median_avp, retention_analysis
        )
        self._record_learning(improvement, score)
        logger.info("ONE improvement for the next video: %s", improvement)

        if median_ctr > 0 and ctr >= median_ctr and median_avp > 0 and avp_pct >= median_avp:
            verdict = "above median - hold the pattern and push one notch further"
        elif median_ctr > 0 and ctr < median_ctr * 0.8:
            verdict = "below median - packaging (title/thumbnail) is the bottleneck"
        elif median_avp > 0 and avp_pct < median_avp * 0.8:
            verdict = "below median - retention/pacing is the bottleneck"
        elif not history:
            verdict = "no history yet - this video sets the baseline"
        else:
            verdict = "at median - improve one thing: {}".format(improvement)

        ctx["analytics"] = {
            "ctr": ctr,
            "avd_sec": round(avd_sec, 1),
            "avp_pct": avp_pct,
            "retention": {str(k): v for k, v in retention_map.items()},
            "subs_gained": int(metrics.get("subs_gained", 0) or 0),
            "watch_minutes": round(float(metrics.get("watch_minutes", 0) or 0), 1),
            "verdict": verdict,
            "median_ctr": median_ctr,
            "median_avp": median_avp,
            "improvement": improvement,
            "retention_analysis": retention_analysis,
            "simulated": bool(metrics.get("simulated")),
        }
        ctx["next_improvement"] = improvement
        return ctx
