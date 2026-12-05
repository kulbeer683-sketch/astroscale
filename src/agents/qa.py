"""QA agent (agent 10): the three-stage quality gate.

Stage 1 - Script QA: word count vs target, hook present, payoff present,
no unverified / invented claims.
Stage 2 - Audio QA: file exists, non-empty, duration within 20% of target.
Stage 3 - Video QA: file exists, non-empty, duration within 20% of target,
thumbnail exists.

Sets ``ctx["qa_report"]`` and ``ctx["qa_passed"]``. The orchestrator must
block upload when ``qa_passed`` is False. Never crashes on missing files
or missing tools: an uncheckable duration is a warning, not a pass.
"""

from __future__ import annotations

import json
import logging
import re
import shutil
import subprocess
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
    from src.utils import safe_filename as _safe_filename
except Exception:  # pragma: no cover
    try:
        from utils import safe_filename as _safe_filename
    except Exception:
        _safe_filename = None

try:
    from src.utils import clamp as _clamp_fn
except Exception:  # pragma: no cover
    try:
        from utils import clamp as _clamp_fn
    except Exception:
        _clamp_fn = None

if setup_logging is not None:
    try:
        logger = setup_logging(__name__)
    except Exception:
        logger = logging.getLogger(__name__)
else:
    logger = logging.getLogger(__name__)

HOOK_PATTERNS = (
    "imagine", "what if", "ever wondered", "have you ever", "in this video",
    "today", "?", "stop scrolling", "nobody tells you", "the truth about",
)
PAYOFF_PATTERNS = (
    "now you know", "that's why", "that is why", "the answer", "in the end",
    "so next time", "remember", "bottom line", "to sum up", "finally",
)


def _pick(ctx: dict, *keys):
    for key in keys:
        value = ctx.get(key)
        if value not in (None, "", [], {}):
            return value
    return None


def _word_count(text: str) -> int:
    return len(str(text or "").split())


def _contains_any(text: str, patterns) -> bool:
    lowered = str(text or "").lower()
    return any(p in lowered for p in patterns)


def _target_word_range(video_length_min) -> tuple:
    try:
        minutes = int(video_length_min)
    except (TypeError, ValueError):
        minutes = 9
    if minutes <= 0:
        minutes = 9
    if minutes == 9:
        return 1200, 1500
    return int(minutes * 133), int(minutes * 167)


def _ffprobe_duration(path: Path):
    """Return media duration in seconds via ffprobe, or None if unavailable."""
    if shutil.which("ffprobe") is None:
        return None
    try:
        result = subprocess.run(
            [
                "ffprobe", "-v", "error", "-show_entries", "format=duration",
                "-of", "default=noprint_wrappers=1:nokey=1", str(path),
            ],
            capture_output=True, text=True, timeout=60,
        )
        value = (result.stdout or "").strip()
        return float(value) if value else None
    except Exception as exc:
        logger.debug("ffprobe failed for %s: %s", path, exc)
        return None


def _media_duration(path: Path):
    """Best-effort duration in seconds; None when it cannot be measured."""
    duration = _ffprobe_duration(path)
    if duration is not None:
        return duration
    if path.suffix.lower() == ".wav":
        try:
            import wave

            with wave.open(str(path), "rb") as handle:
                return handle.getnframes() / float(handle.getframerate() or 1)
        except Exception:
            return None
    try:
        import mutagen  # type: ignore

        audio = mutagen.File(str(path))
        if audio is not None and getattr(audio, "info", None) is not None:
            return float(audio.info.length)
    except Exception:
        pass
    return None


class QAAgent:
    """Three-stage quality gate. ``run(ctx)`` returns the updated ctx."""

    def __init__(self, settings):
        self.settings = settings
        video_length = getattr(settings, "video_length_min", 9) if settings else 9
        try:
            self.video_length_min = int(video_length)
        except (TypeError, ValueError):
            self.video_length_min = 9
        self.target_seconds = self.video_length_min * 60

    # -- stage 1: script -------------------------------------------------
    def _check_script(self, ctx: dict) -> dict:
        errors = []
        checks = {}
        script_text = _pick(ctx, "script", "script_text", "narration")
        script_path = _pick(ctx, "script_path", "script_file")
        if isinstance(script_text, dict):
            # ctx["script"] is a dict: {full_text, scenes, hook, chapters}.
            # Count only the narration text, not the dict repr (which would
            # double-count scenes and blow past the word target).
            script_text = script_text.get("full_text", "") or ""
        if not script_text and script_path:
            try:
                script_text = Path(script_path).read_text(encoding="utf-8")
            except Exception as exc:
                errors.append("Could not read script file {}: {}".format(script_path, exc))
        script_text = str(script_text or "")

        low, high = _target_word_range(self.video_length_min)
        words = _word_count(script_text)
        checks["word_count"] = words
        checks["target_word_range"] = [low, high]
        if words == 0:
            errors.append("Script is empty or missing.")
        elif words < low:
            errors.append(
                "Script is {} words, below the {}-{} target for a {}-minute video.".format(
                    words, low, high, self.video_length_min
                )
            )
        elif words > high:
            errors.append(
                "Script is {} words, above the {}-{} target for a {}-minute video.".format(
                    words, low, high, self.video_length_min
                )
            )

        hook = _pick(ctx, "hook", "script_hook")
        if not hook:
            script_dict = ctx.get("script")
            if isinstance(script_dict, dict):
                hook = script_dict.get("hook")
        hook_present = bool(hook) or _contains_any(script_text[:600], HOOK_PATTERNS)
        checks["hook_present"] = hook_present
        if not hook_present:
            errors.append("Script hook missing: opening does not grab attention.")

        payoff_present = _contains_any(script_text[-800:], PAYOFF_PATTERNS)
        checks["payoff_present"] = payoff_present
        if not payoff_present:
            errors.append("Script payoff missing: ending does not deliver a clear payoff.")

        facts = ctx.get("facts") or []
        unverified = []
        if isinstance(facts, list):
            unverified = [
                f.get("text", "") if isinstance(f, dict) else str(f)
                for f in facts
                if isinstance(f, dict) and f.get("verified") is False
            ]
        extra_unverified = ctx.get("unverified_claims") or []
        if isinstance(extra_unverified, list):
            unverified.extend(str(item) for item in extra_unverified)
        checks["unverified_claims"] = len(unverified)
        if unverified:
            errors.append(
                "Invented/unverified claims present ({}): e.g. {}".format(
                    len(unverified), unverified[0][:120]
                )
            )

        return {"passed": not errors, "checks": checks, "errors": errors}

    # -- stage 2: audio --------------------------------------------------
    def _check_audio(self, ctx: dict) -> dict:
        errors = []
        warnings = []
        checks = {}
        audio_path = _pick(ctx, "audio_path", "audio_file", "audio")
        checks["path"] = str(audio_path) if audio_path else None
        if not audio_path:
            errors.append("Audio file path missing from ctx.")
            return {"passed": False, "checks": checks, "errors": errors, "warnings": warnings}
        path = Path(audio_path)
        if not path.exists():
            errors.append("Audio file does not exist: {}".format(path))
            return {"passed": False, "checks": checks, "errors": errors, "warnings": warnings}
        size = path.stat().st_size
        checks["size_bytes"] = size
        if size <= 0:
            errors.append("Audio file is empty: {}".format(path))
        duration = _media_duration(path)
        checks["duration_sec"] = duration
        checks["target_sec"] = self.target_seconds
        if duration is None:
            warnings.append("Audio duration could not be measured; duration check skipped.")
        elif abs(duration - self.target_seconds) > 0.2 * self.target_seconds:
            errors.append(
                "Audio duration {:.0f}s is more than 20% away from the {}s target.".format(
                    duration, self.target_seconds
                )
            )
        return {
            "passed": not errors,
            "checks": checks,
            "errors": errors,
            "warnings": warnings,
        }

    # -- stage 3: video --------------------------------------------------
    def _check_video(self, ctx: dict) -> dict:
        errors = []
        warnings = []
        checks = {}
        video_path = _pick(ctx, "video_path", "video_file", "video")
        checks["path"] = str(video_path) if video_path else None
        if not video_path:
            errors.append("Video file path missing from ctx.")
            return {"passed": False, "checks": checks, "errors": errors, "warnings": warnings}
        path = Path(video_path)
        if not path.exists():
            errors.append("Video file does not exist: {}".format(path))
            return {"passed": False, "checks": checks, "errors": errors, "warnings": warnings}
        size = path.stat().st_size
        checks["size_bytes"] = size
        if size <= 0:
            errors.append("Video file is empty: {}".format(path))
        duration = _media_duration(path)
        checks["duration_sec"] = duration
        checks["target_sec"] = self.target_seconds
        if duration is None:
            warnings.append("Video duration could not be measured; duration check skipped.")
        elif abs(duration - self.target_seconds) > 0.2 * self.target_seconds:
            errors.append(
                "Video duration {:.0f}s is more than 20% away from the {}s target.".format(
                    duration, self.target_seconds
                )
            )
        thumbnail_path = _pick(
            ctx, "thumbnail_path", "thumbnail_best", "thumbnail_file", "thumbnail_image"
        )
        if isinstance(thumbnail_path, list):
            thumbnail_path = thumbnail_path[0] if thumbnail_path else None
        if thumbnail_path is None:
            listed = ctx.get("thumbnails")
            if isinstance(listed, list) and listed:
                thumbnail_path = listed[0]
        checks["thumbnail_path"] = str(thumbnail_path) if thumbnail_path else None
        if not thumbnail_path or not Path(thumbnail_path).exists():
            errors.append("Thumbnail file missing: {}".format(thumbnail_path))
        else:
            try:
                from PIL import Image

                with Image.open(thumbnail_path) as image:
                    checks["thumbnail_size"] = list(image.size)
                    if image.size[0] < 1280 or image.size[1] < 720:
                        warnings.append(
                            "Thumbnail is {}x{}, below the recommended 1280x720.".format(
                                image.size[0], image.size[1]
                            )
                        )
            except Exception:
                warnings.append("Thumbnail dimensions could not be verified.")
        return {
            "passed": not errors,
            "checks": checks,
            "errors": errors,
            "warnings": warnings,
        }

    # -- run ---------------------------------------------------------------
    def run(self, ctx: dict) -> dict:
        ctx = dict(ctx or {})
        script_stage = self._check_script(ctx)
        audio_stage = self._check_audio(ctx)
        video_stage = self._check_video(ctx)
        errors = (
            script_stage["errors"] + audio_stage["errors"] + video_stage["errors"]
        )
        passed = not errors
        ctx["qa_report"] = {
            "passed": passed,
            "stages": {
                "script": script_stage,
                "audio": audio_stage,
                "video": video_stage,
            },
            "errors": errors,
        }
        ctx["qa_passed"] = passed
        if passed:
            logger.info("QA passed for %r.", ctx.get("title") or ctx.get("topic"))
        else:
            logger.warning("QA FAILED (%d errors): %s", len(errors), "; ".join(errors))
        return ctx
