#!/usr/bin/env python3
"""Autopilot YouTuber — command-line entry point.

Usage:
    python main.py                          # full run, niche from .env
    python main.py --niche finance
    python main.py --dry-run                # build everything, never upload
    python main.py --topic "Why Time Slows Down Near a Black Hole"
    python main.py --niche space --skip-upload

Exit code 0 = success, 1 = failure. A dry run needs no API keys.
This project is generic: it works for any channel. No channel name is
hardcoded anywhere — connect your own channel once with
``python scripts/connect_channel.py`` (see CONNECT_YOUTUBE.md).
"""

from __future__ import annotations
import PIL.Image as _pil_img
if not hasattr(_pil_img, "ANTIALIAS"):
    _pil_img.ANTIALIAS = _pil_img.LANCZOS

import argparse
import json
import os
import sys
from pathlib import Path

# Make the repo root importable no matter where the script is run from.
REPO_ROOT = Path(__file__).resolve().parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def parse_args(argv=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Autopilot YouTuber — make and upload one video."
    )
    parser.add_argument(
        "--niche",
        default=None,
        help="Niche to run (space or finance). Default: NICHE from .env / settings.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Build the video and metadata but never upload to YouTube.",
    )
    parser.add_argument(
        "--topic",
        default=None,
        help="Run one specific topic instead of picking the next unused topic.",
    )
    parser.add_argument(
        "--skip-upload",
        action="store_true",
        help="Build everything but skip the upload step (video stays in output/).",
    )
    parser.add_argument(
        "--shorts-only",
        action="store_true",
        help="Shorts-only mode: cut and upload ONE Short from the latest "
        "long video (data/latest_episode.json) instead of building a new "
        "long video. Same as setting SHORTS_ONLY=1 (used by shorts.yml).",
    )
    return parser.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)

    from config.settings import load_settings
    from src.utils import redact_secrets, safe_filename, setup_logging, today_str

    logger = setup_logging("main")
    try:
        settings = load_settings()
    except Exception as exc:  # noqa: BLE001 - report and exit 1
        logger.error("Could not load settings: %s", redact_secrets(str(exc)))
        return 1

    if args.niche:
        settings.niche = args.niche.strip().lower()
    if args.dry_run:
        settings.dry_run = True
    if args.skip_upload:
        # Reuse the dry-run upload skip without changing other behaviour.
        settings.dry_run = True
    shorts_only = bool(args.shorts_only) or os.environ.get(
        "SHORTS_ONLY", ""
    ).strip().lower() in ("1", "true", "yes", "y", "on")

    logger.info(
        "Starting Autopilot YouTuber: niche=%s dry_run=%s shorts_only=%s topic=%s",
        settings.niche,
        settings.dry_run,
        shorts_only,
        args.topic or "<auto>",
    )
    logger.info("Settings: %s", redact_secrets(json.dumps(settings.summary_for_log(), default=str)))

    ctx = {
        "niche": settings.niche,
        # Agents expect ctx["topic"] to be a dict {title, angle, ...};
        # a --topic string is converted to that shape here.
        "topic": (
            {"title": args.topic, "slug": safe_filename(args.topic, max_len=80)}
            if args.topic
            else None
        ),
        "topic_title": args.topic,
        "date_str": today_str(settings.timezone),
        "dry_run": settings.dry_run,
        "skip_upload": bool(args.skip_upload),
        "shorts_only": shorts_only,
    }

    try:
        from src.orchestrator import Orchestrator

        report = Orchestrator(settings).run(ctx)
    except Exception as exc:  # noqa: BLE001 - top-level guard, exit 1
        logger.exception("Pipeline crashed: %s", redact_secrets(str(exc)))
        return 1

    print(json.dumps(report, indent=2, default=str))
    success = bool(report.get("success"))
    if success:
        logger.info("Done: %s", report.get("summary", "run completed"))
    else:
        logger.error("Run failed: %s", report.get("error", "unknown error"))
    return 0 if success else 1


if __name__ == "__main__":
    raise SystemExit(main())
