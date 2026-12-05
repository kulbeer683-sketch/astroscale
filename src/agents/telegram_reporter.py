"""Telegram reporter agent (agent 15): daily reporting to Telegram.

Sends the nightly report (topic, title, video URL or skip reason, CTR /
AVD / AVP when present, monetization remaining, tomorrow's one
improvement), plus morning and after-upload variants. Dispatch is driven
by ``ctx["telegram_stage"]`` (``"morning"`` / ``"after_upload"`` /
anything else means nightly). Without Telegram credentials it logs and
returns ``telegram_sent=False`` - it never crashes. Messages are HTML
escaped, truncated to 4000 characters, and never include secrets.
"""

from __future__ import annotations

import html
import logging
import time

try:
    import requests
except Exception:  # pragma: no cover - requests is a pinned dependency
    requests = None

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

if setup_logging is not None:
    try:
        logger = setup_logging(__name__)
    except Exception:
        logger = logging.getLogger(__name__)
else:
    logger = logging.getLogger(__name__)

MAX_MESSAGE_CHARS = 4000
SEND_ATTEMPTS = 3
SEND_TIMEOUT = 15


def _esc(value) -> str:
    return html.escape(str(value if value is not None else ""), quote=False)


class TelegramReporterAgent:
    """Send pipeline reports to Telegram via the Bot API."""

    def __init__(self, settings):
        self.settings = settings

    # -- transport -----------------------------------------------------------
    def _has_telegram(self) -> bool:
        if self.settings is None:
            return False
        has_flag = getattr(self.settings, "has_telegram", None)
        if isinstance(has_flag, bool):
            return has_flag
        return bool(
            getattr(self.settings, "telegram_bot_token", None)
            and getattr(self.settings, "telegram_chat_id", None)
        )

    def send(self, text: str) -> bool:
        """Send one message. Returns True on success, False otherwise."""
        if not self._has_telegram():
            logger.warning("Telegram credentials missing; message not sent.")
            return False
        if requests is None:
            logger.warning("requests is not installed; cannot send Telegram message.")
            return False
        token = str(getattr(self.settings, "telegram_bot_token"))
        chat_id = str(getattr(self.settings, "telegram_chat_id"))
        safe_text = _esc(text)[:MAX_MESSAGE_CHARS]
        url = "https://api.telegram.org/bot{}/sendMessage".format(token)
        payload = {
            "chat_id": chat_id,
            "text": safe_text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        last_error = None
        for attempt in range(1, SEND_ATTEMPTS + 1):
            try:
                response = requests.post(url, json=payload, timeout=SEND_TIMEOUT)
                if response.status_code == 200:
                    return True
                last_error = "HTTP {}: {}".format(response.status_code, response.text[:200])
                logger.warning("Telegram send failed (attempt %d): %s", attempt, last_error)
            except Exception as exc:
                last_error = str(exc)
                logger.warning("Telegram send failed (attempt %d): %s", attempt, exc)
            if attempt < SEND_ATTEMPTS:
                time.sleep(2 ** attempt)
        logger.error("Telegram send failed after %d attempts: %s", SEND_ATTEMPTS, last_error)
        return False

    # -- message builders ------------------------------------------------------
    def _video_line(self, ctx: dict) -> str:
        upload = ctx.get("upload") or {}
        if isinstance(upload, dict) and upload.get("url"):
            return "Video: {}".format(upload["url"])
        if isinstance(upload, dict) and upload.get("skipped"):
            return "Upload skipped: {}".format(upload.get("reason", "unknown reason"))
        return "Upload: pending / not run yet"

    def _metrics_lines(self, ctx: dict) -> list:
        analytics = ctx.get("analytics") or {}
        if not isinstance(analytics, dict) or not analytics:
            return []
        lines = []
        if analytics.get("ctr") is not None:
            lines.append("CTR: {}% (median {}%)".format(analytics["ctr"], analytics.get("median_ctr", "?")))
        if analytics.get("avd_sec") is not None:
            lines.append(
                "Avg view duration: {}s ({}% watched)".format(
                    analytics["avd_sec"], analytics.get("avp_pct", "?")
                )
            )
        if analytics.get("verdict"):
            lines.append("Verdict: {}".format(analytics["verdict"]))
        return lines

    def _monetization_line(self, ctx: dict) -> str:
        monetization = ctx.get("monetization") or {}
        if not isinstance(monetization, dict) or not monetization:
            return ""
        return "Monetization: {}/1000 subs ({} left), {:.0f}/240000 watch min ({} left), {} days left, pace: {}.".format(
            monetization.get("subs", "?"),
            monetization.get("subs_remaining", "?"),
            monetization.get("watch_minutes", 0),
            monetization.get("watch_minutes_remaining", "?"),
            monetization.get("days_left", "?"),
            monetization.get("pace", "?"),
        )

    def nightly_report(self, ctx: dict) -> str:
        lines = ["Nightly Autopilot Report"]
        lines.append("Topic: {}".format(ctx.get("topic") or "n/a"))
        lines.append("Title: {}".format(ctx.get("title") or "n/a"))
        lines.append(self._video_line(ctx))
        lines.extend(self._metrics_lines(ctx))
        monetization_line = self._monetization_line(ctx)
        if monetization_line:
            lines.append(monetization_line)
        improvement = ctx.get("next_improvement") or (ctx.get("analytics") or {}).get("improvement")
        lines.append(
            "Tomorrow's one improvement: {}".format(improvement or "hold the winning pattern")
        )
        return "\n".join(lines)

    def morning_report(self, ctx: dict) -> str:
        best_time = ctx.get("best_time") or {}
        lines = ["Morning Plan - Autopilot YouTuber"]
        lines.append("Today's topic: {}".format(ctx.get("topic") or "to be picked by research"))
        if isinstance(best_time, dict) and best_time.get("long_time_et"):
            lines.append(
                "Publish long video at {} ET (Shorts: {}). {}".format(
                    best_time["long_time_et"],
                    ", ".join(best_time.get("shorts_times_et", [])),
                    best_time.get("reason", ""),
                )
            )
        monetization_line = self._monetization_line(ctx)
        if monetization_line:
            lines.append(monetization_line)
        return "\n".join(lines)

    def after_upload_report(self, ctx: dict) -> str:
        lines = ["Upload Complete - Autopilot YouTuber"]
        lines.append("Title: {}".format(ctx.get("title") or "n/a"))
        lines.append(self._video_line(ctx))
        upload = ctx.get("upload") or {}
        if isinstance(upload, dict) and upload.get("published_at"):
            lines.append("Published at: {}".format(upload["published_at"]))
        return "\n".join(lines)

    # -- run -------------------------------------------------------------------
    def run(self, ctx: dict) -> dict:
        ctx = dict(ctx or {})
        stage = str(ctx.get("telegram_stage") or "nightly").lower()
        if stage == "morning":
            text = self.morning_report(ctx)
        elif stage == "after_upload":
            text = self.after_upload_report(ctx)
        else:
            text = self.nightly_report(ctx)
        if not self._has_telegram():
            logger.warning("Telegram not configured; nightly report not sent.")
            ctx["telegram_sent"] = False
            ctx["telegram_stage"] = stage
            return ctx
        sent = self.send(text)
        ctx["telegram_sent"] = sent
        ctx["telegram_stage"] = stage
        if not sent:
            ctx["telegram_error"] = "Failed to deliver Telegram message after retries."
        return ctx
