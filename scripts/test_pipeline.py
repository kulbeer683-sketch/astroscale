#!/usr/bin/env python3
"""Smoke test for the Autopilot YouTuber pipeline.

Modes:
    python scripts/test_pipeline.py
        Dry run (default): runs the Orchestrator in dry-run mode with no
        API keys (DRY_RUN=true, keys blanked), then verifies the outputs:
        script text, audio file, video (or a handled video error), and
        thumbnails. Prints PASS/FAIL per check. Exits 0 only if the
        script, audio and thumbnail checks pass.

    python scripts/test_pipeline.py --analytics-only
        Nightly analytics only: runs the Analytics, Monetization and
        Telegram reporter agents best-effort (falls back to a report
        built from local state when an agent is unavailable) and prints
        the report. Always exits 0, even when YouTube / Telegram
        credentials are missing — missing credentials are warnings here,
        not failures.

    python scripts/test_pipeline.py --no-dry-run
        Same checks, but allows a real (uploading) run. Only use this
        deliberately; the default is the safe dry run.

This script is defensive about sibling modules that may not exist yet
(src.orchestrator, src.agents.*, config.settings): when a module is
missing it reports the fact as a failed check (dry run) or a warning
(analytics-only) instead of crashing with a traceback.
"""

from __future__ import annotations

import argparse
import inspect
import json
import logging
import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

# ---------------------------------------------------------------------------
# Shared contracts (guarded: sibling work may not have landed them yet).
# ---------------------------------------------------------------------------
try:
    from config.settings import load_settings
except Exception:  # noqa: BLE001 - contract module not present yet
    load_settings = None

try:
    from src.utils import setup_logging
except Exception:  # noqa: BLE001 - contract module not present yet
    setup_logging = None

try:
    from dotenv import load_dotenv as _load_dotenv
except Exception:  # noqa: BLE001 - python-dotenv not installed
    _load_dotenv = None

logger = logging.getLogger("test_pipeline")

API_KEY_ENV_VARS = (
    "GEMINI_API_KEY",
    "GROQ_API_KEY",
    "OPENAI_API_KEY",
    "ELEVENLABS_API_KEY",
    "PEXELS_API_KEY",
    "PIXABAY_API_KEY",
    "NASA_API_KEY",
)

SCRIPT_KEYS = ("script", "script_text", "narration", "script_markdown")
MIN_SCRIPT_CHARS = 200


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------
def _init_logging() -> None:
    if setup_logging is not None:
        try:
            setup_logging()
            return
        except Exception:  # noqa: BLE001 - fall through to basicConfig
            pass
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )


def _load_settings():
    if _load_dotenv is not None:
        _load_dotenv(REPO_ROOT / ".env", override=False)
    if load_settings is not None:
        try:
            return load_settings()
        except Exception as exc:  # noqa: BLE001 - fall back to env object
            logger.warning("load_settings() failed (%s); using env values.", exc)
    from types import SimpleNamespace

    return SimpleNamespace(
        niche=os.environ.get("NICHE", "space"),
        language=os.environ.get("LANGUAGE", "en-US"),
        timezone=os.environ.get("TIMEZONE", "America/New_York"),
        video_length_min=int(os.environ.get("VIDEO_LENGTH_MIN", "9") or 9),
        upload_privacy=os.environ.get("UPLOAD_PRIVACY", "public"),
        dry_run=os.environ.get("DRY_RUN", "false").lower() == "true",
        base_dir=str(REPO_ROOT),
        data_dir=str(REPO_ROOT / "data"),
        output_dir=str(REPO_ROOT / "output"),
        has_telegram=bool(
            os.environ.get("TELEGRAM_BOT_TOKEN")
            and os.environ.get("TELEGRAM_CHAT_ID")
        ),
        has_youtube=bool(os.environ.get("YOUTUBE_REFRESH_TOKEN")),
    )


def _newest(paths: list[Path]) -> Path | None:
    existing = [p for p in paths if p.is_file()]
    if not existing:
        return None
    return max(existing, key=lambda p: p.stat().st_mtime)


def _glob_newest(directory: Path, patterns: tuple[str, ...]) -> Path | None:
    found: list[Path] = []
    for pattern in patterns:
        found.extend(directory.rglob(pattern))
    return _newest(found)


def _load_json_file(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 - unreadable / invalid JSON
        return None
    return data if isinstance(data, dict) else None


def _read_state(path: Path) -> dict:
    data = _load_json_file(path)
    return data if data is not None else {}


def _print_check(name: str, status: str, detail: str) -> None:
    print(f"[{status}] {name}: {detail}")


# ---------------------------------------------------------------------------
# Dry-run pipeline execution
# ---------------------------------------------------------------------------
def _invoke_with_niche_if_accepted(func, niche: str):
    """Call a callable, passing the niche in the shape it accepts.

    - No parameters: call with no arguments.
    - A ctx/context dict parameter: pass {"niche": <niche>}.
    - A niche/topic parameter: pass the niche string.
    - Any other single parameter: pass the niche string.
    """
    try:
        params = list(inspect.signature(func).parameters.values())
    except (TypeError, ValueError):
        params = []
    positional = [
        p for p in params
        if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)
    ]
    if not positional and not any(
        p.kind == p.VAR_POSITIONAL for p in params
    ):
        return func()
    first = positional[0] if positional else None
    if first is not None and first.name in ("ctx", "context"):
        return func({"niche": niche})
    if first is not None and first.default is not inspect.Parameter.empty:
        return func()
    return func(niche)


def _run_orchestrator_in_process(settings, niche: str) -> tuple[bool, str, dict]:
    """Try the Orchestrator directly. Returns (ok, detail, ctx dict)."""
    orchestrator_cls = None
    import importlib

    try:
        module = importlib.import_module("src.orchestrator")
    except Exception as exc:  # noqa: BLE001 - module not present yet
        return False, f"src.orchestrator import failed: {exc}", {}
    for class_name in ("TeamOrchestrator", "Orchestrator"):
        candidate = getattr(module, class_name, None)
        if isinstance(candidate, type):
            orchestrator_cls = candidate
            break
    if orchestrator_cls is None:
        return False, (
            "src.orchestrator has no TeamOrchestrator / Orchestrator class."
        ), {}
    try:
        try:
            orchestrator = orchestrator_cls(settings)
        except TypeError:
            orchestrator = orchestrator_cls()
    except Exception as exc:  # noqa: BLE001 - constructor failed
        return False, f"{orchestrator_cls.__name__}() failed: {exc}", {}
    for method in ("run", "run_daily", "run_pipeline", "execute", "run_once"):
        func = getattr(orchestrator, method, None)
        if not callable(func):
            continue
        try:
            result = _invoke_with_niche_if_accepted(func, niche)
            ctx = result if isinstance(result, dict) else {}
            detail = f"{orchestrator_cls.__name__}.{method}() completed."
            if ctx.get("success") is False:
                detail += f" Pipeline reported failure: {ctx.get('error') or 'unknown error'}."
            return True, detail, ctx
        except Exception as exc:  # noqa: BLE001 - try the next method
            return False, f"{orchestrator_cls.__name__}.{method}() raised: {exc}", {}
    return False, (
        f"{orchestrator_cls.__name__} has no runnable method "
        "(run/run_daily/...)."
    ), {}


def _run_main_subprocess(niche: str, dry_run: bool) -> tuple[bool, str]:
    """Run `python main.py --niche <niche> [--dry-run]` as a subprocess."""
    main_py = REPO_ROOT / "main.py"
    if not main_py.exists():
        return False, "main.py not found in repo root."
    env = dict(os.environ)
    env["DRY_RUN"] = "true" if dry_run else env.get("DRY_RUN", "false")
    if dry_run:
        for key in API_KEY_ENV_VARS:
            env[key] = ""
    command = [sys.executable, "main.py", "--niche", niche]
    if dry_run:
        command.append("--dry-run")
    try:
        result = subprocess.run(
            command, cwd=str(REPO_ROOT), env=env,
            capture_output=True, text=True, timeout=3600,
        )
    except subprocess.TimeoutExpired:
        return False, "main.py timed out after 3600s."
    except Exception as exc:  # noqa: BLE001 - subprocess launch failed
        return False, f"could not run main.py: {exc}"
    if result.returncode != 0:
        tail = (result.stderr or result.stdout or "").strip().splitlines()[-5:]
        return False, "main.py exited %d: %s" % (
            result.returncode, " | ".join(tail)
        )
    return True, "main.py --dry-run completed successfully."


def _run_pipeline_dry_run(settings, niche: str, dry_run: bool) -> tuple[bool, str, dict]:
    """Run the pipeline once (in-process orchestrator, else main.py).

    Returns (ok, detail, ctx). The ctx dict comes from the in-process
    orchestrator run when available; it carries the script text and the
    audio/video/thumbnail paths the pipeline produced.
    """
    os.environ["DRY_RUN"] = "true" if dry_run else "false"
    if dry_run:
        for key in API_KEY_ENV_VARS:
            os.environ[key] = ""
    ok, detail, ctx = _run_orchestrator_in_process(settings, niche)
    if ok:
        return ok, detail, ctx
    in_process_detail = detail
    ok, detail = _run_main_subprocess(niche, dry_run)
    if ok:
        return ok, detail, {}
    return False, f"{in_process_detail} Fallback also failed: {detail}", {}


# ---------------------------------------------------------------------------
# Dry-run output verification
# ---------------------------------------------------------------------------
def _script_text_from_value(value) -> str:
    """Extract script text from a ctx value (str or dict with full_text)."""
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        for key in ("full_text", "script_text", "narration", "text"):
            text = value.get(key)
            if isinstance(text, str) and text.strip():
                return text
        scenes = value.get("scenes")
        if isinstance(scenes, list):
            return " ".join(
                str(s.get("narration", ""))
                for s in scenes if isinstance(s, dict)
            )
    return ""


def _find_script(output_dir: Path, ctx: dict | None = None) -> tuple[str | None, str]:
    """Locate the script text: orchestrator ctx first, then report files.

    Returns (location description, detail). Location is None when missing.
    """
    if ctx:
        for key in SCRIPT_KEYS:
            value = ctx.get(key)
            text = _script_text_from_value(value)
            if len(text.strip()) >= MIN_SCRIPT_CHARS:
                words = ""
                if isinstance(value, dict) and value.get("word_count"):
                    words = f" ({value['word_count']} words)"
                return "orchestrator ctx", (
                    f"{len(text.strip())} chars in ctx['{key}']{words}"
                )
    reports_dir = output_dir / "reports"
    if reports_dir.is_dir():
        for report in sorted(reports_dir.glob("*.json"), reverse=True):
            data = _load_json_file(report)
            if data is None:
                continue
            for key in SCRIPT_KEYS:
                text = _script_text_from_value(data.get(key))
                if len(text.strip()) >= MIN_SCRIPT_CHARS:
                    return str(report.relative_to(REPO_ROOT)), (
                        f"{len(text.strip())} chars in '{key}'"
                    )
    for pattern in ("*.txt", "*.md"):
        found = _glob_newest(output_dir, (f"**/{pattern}",))
        if found is not None and len(found.read_text(
            encoding="utf-8", errors="ignore"
        ).strip()) >= MIN_SCRIPT_CHARS:
            return str(found.relative_to(REPO_ROOT)), "script text file"
    return None, "no script text found in ctx, output/reports/*.json or output/**/*.txt|md"


def _existing_path(value) -> Path | None:
    if not value:
        return None
    path = Path(str(value))
    return path if path.is_file() else None


def _check_video_handled(output_dir: Path, ctx: dict | None = None) -> tuple[str, str]:
    """PASS if an mp4 exists; WARN if a video error was recorded and handled."""
    if ctx:
        video = _existing_path(ctx.get("video_path"))
        if video is not None:
            return "PASS", f"video found: {video}"
        video_error = ctx.get("video_error")
        if video_error:
            return "WARN", (
                f"no mp4 produced, but the failure was recorded in ctx "
                f"(video_error: {str(video_error)[:160]})"
            )
    video = _glob_newest(output_dir / "videos", ("*.mp4",))
    if video is not None:
        return "PASS", f"video found: {video.relative_to(REPO_ROOT)}"
    reports_dir = output_dir / "reports"
    if reports_dir.is_dir():
        for report in sorted(reports_dir.glob("*.json"), reverse=True):
            data = _load_json_file(report)
            if data is None:
                continue
            for key in ("error", "errors", "video_error", "video_status", "qa"):
                value = data.get(key)
                if value:
                    return "WARN", (
                        f"no mp4 produced, but the failure was recorded in "
                        f"{report.name} ({key}: {str(value)[:160]})"
                    )
    return "FAIL", "no .mp4 under output/videos and no report documents the error"


def verify_dry_run_outputs(
    settings, niche: str, ctx: dict | None = None
) -> dict[str, tuple[str, str]]:
    """Check script / audio / video / thumbnails. Returns name -> (status, detail).

    The orchestrator ctx (when the run was in-process) is checked first:
    it carries the script dict and the audio/video/thumbnail paths. The
    filesystem scan is the fallback for subprocess runs.
    """
    output_dir = Path(getattr(settings, "output_dir", None) or (REPO_ROOT / "output"))
    ctx = ctx or {}
    checks: dict[str, tuple[str, str]] = {}

    script_location, script_detail = _find_script(output_dir, ctx)
    checks["script"] = (
        ("PASS", f"script text found: {script_location} ({script_detail})")
        if script_location is not None
        else ("FAIL", script_detail)
    )

    audio = _existing_path(ctx.get("audio_path"))
    if audio is None:
        audio = _glob_newest(output_dir / "audio", ("*.mp3", "*.wav", "*.ogg"))
    if audio is None:
        audio = _glob_newest(output_dir, ("*.mp3", "*.wav", "*.ogg"))
    checks["audio"] = (
        ("PASS", f"audio found: {audio}")
        if audio is not None
        else ("FAIL", "no .mp3/.wav/.ogg under output/audio")
    )

    checks["video"] = _check_video_handled(output_dir, ctx)

    thumb = None
    thumb_candidates = ctx.get("thumbnails") or []
    if isinstance(thumb_candidates, (list, tuple)):
        for candidate in thumb_candidates:
            thumb = _existing_path(candidate)
            if thumb is not None:
                break
    if thumb is None:
        thumb = _existing_path(ctx.get("thumbnail_path") or ctx.get("thumbnail_best"))
    if thumb is None:
        thumb = _glob_newest(output_dir / "thumbnails", ("*.jpg", "*.jpeg", "*.png"))
    if thumb is None:
        thumb = _glob_newest(output_dir, ("*.jpg", "*.jpeg", "*.png"))
    checks["thumbnails"] = (
        ("PASS", f"thumbnail found: {thumb}")
        if thumb is not None
        else ("FAIL", "no .jpg/.png under output/thumbnails")
    )
    return checks


# ---------------------------------------------------------------------------
# Analytics-only mode
# ---------------------------------------------------------------------------
def _import_agent(module_path: str, class_name: str):
    import importlib

    module = importlib.import_module(module_path)
    cls = getattr(module, class_name)
    return cls


def _instantiate_agent(cls, settings):
    try:
        return cls(settings)
    except TypeError:
        return cls()


def _call_methods(obj, method_names: tuple[str, ...]) -> list[str]:
    """Call the first matching method; return its output as text lines."""
    for name in method_names:
        func = getattr(obj, name, None)
        if not callable(func):
            continue
        result = _invoke_with_niche_if_accepted(func, os.environ.get("NICHE", "space"))
        lines: list[str] = []
        if isinstance(result, dict):
            lines = [f"{key}: {value}" for key, value in result.items()]
        elif isinstance(result, str) and result.strip():
            lines = [result]
        elif result is not None:
            lines = [str(result)]
        return lines
    return []


def _send_telegram_best_effort(text: str) -> bool:
    """Send a Telegram message if credentials exist. Never raises."""
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        logger.warning("Telegram credentials missing; skipping Telegram report.")
        return False
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = {"chat_id": chat_id, "text": text[:4000]}
    try:
        import requests

        response = requests.post(url, json=payload, timeout=20)
        response.raise_for_status()
        return True
    except Exception:  # noqa: BLE001 - requests missing or failed; try urllib
        pass
    try:
        import urllib.request

        request = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=20):
            return True
    except Exception as exc:  # noqa: BLE001 - Telegram is best-effort only
        logger.warning("Telegram send failed (best-effort, continuing): %s", exc)
        return False


def _local_state_report() -> list[str]:
    """Build a nightly report from data/state.json + data/learnings.json."""
    state = _read_state(REPO_ROOT / "data" / "state.json")
    learnings = _read_state(REPO_ROOT / "data" / "learnings.json")
    lines = ["Nightly report (from local state — agent modules unavailable):"]
    if state:
        lines.append(f"  videos_uploaded: {state.get('videos_uploaded', '?')}")
        done = state.get("done_topics") or state.get("used_topics") or []
        lines.append(f"  topics used so far: {len(done)}")
        lines.append(f"  last_run: {state.get('last_run', 'unknown')}")
    else:
        lines.append("  no data/state.json found yet (no runs recorded).")
    if learnings:
        entries = learnings.get("entries") or learnings.get("learnings") or []
        lines.append(f"  learnings recorded: {len(entries) if isinstance(entries, list) else 1}")
    return lines


def run_analytics_only(settings) -> int:
    """Best-effort analytics + monetization + Telegram report. Always 0."""
    print("Analytics-only mode: best-effort nightly report.")
    report_lines: list[str] = []
    attempted: list[str] = []

    agent_specs = [
        ("src.agents.analytics", "AnalyticsAgent",
         ("run", "generate_report", "nightly_report", "collect", "analyze")),
        ("src.agents.monetization", "MonetizationAgent",
         ("run", "report", "monetization_report", "check_progress")),
        ("src.agents.telegram_reporter", "TelegramReporterAgent",
         ("run", "send_daily_report", "send_report", "send_nightly_report")),
    ]
    telegram_sent = False
    for module_path, class_name, methods in agent_specs:
        attempted.append(class_name)
        try:
            cls = _import_agent(module_path, class_name)
            agent = _instantiate_agent(cls, settings)
            lines = _call_methods(agent, methods)
            if lines:
                report_lines.append(f"--- {class_name} ---")
                report_lines.extend(lines)
            if class_name == "TelegramReporterAgent" and lines:
                telegram_sent = True
            logger.info("%s ran.", class_name)
        except Exception as exc:  # noqa: BLE001 - best-effort only
            logger.warning("%s unavailable or failed (continuing): %s", class_name, exc)

    if not report_lines:
        report_lines = _local_state_report()

    report_text = "\n".join(report_lines)
    print()
    print(report_text)
    print()
    if not telegram_sent:
        sent = _send_telegram_best_effort(
            "Autopilot YouTuber — nightly report\n\n" + report_text
        )
        print("Telegram nightly report sent." if sent else
              "Telegram nightly report skipped (no credentials or send failed).")
    print("Analytics-only run finished (exit 0 by design).")
    return 0


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------
def main(argv: list[str] | None = None) -> int:
    _init_logging()
    parser = argparse.ArgumentParser(
        description="Smoke-test the Autopilot YouTuber pipeline (dry run by default)."
    )
    parser.add_argument(
        "--dry-run",
        dest="dry_run",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Build everything without uploading (default: on).",
    )
    parser.add_argument(
        "--analytics-only",
        action="store_true",
        help="Only run analytics + monetization + Telegram report, no video.",
    )
    parser.add_argument(
        "--niche",
        default=os.environ.get("NICHE", "space"),
        help="Niche to test (default: space).",
    )
    args = parser.parse_args(argv)

    settings = _load_settings()
    niche = args.niche

    if args.analytics_only:
        try:
            return run_analytics_only(settings)
        except Exception as exc:  # noqa: BLE001 - analytics must not fail the job
            logger.warning("Analytics-only run hit an unexpected error: %s", exc)
            print("Analytics-only run finished with warnings (exit 0 by design).")
            return 0

    print(f"Dry-run smoke test (niche={niche}, dry_run={args.dry_run}).")
    ok, detail, ctx = _run_pipeline_dry_run(settings, niche, args.dry_run)
    print(f"Pipeline run: {'OK' if ok else 'FAILED'} — {detail}")
    if not ok:
        print("Pipeline did not complete; output checks below may fail.")
    checks = verify_dry_run_outputs(settings, niche, ctx)
    print()
    for name, (status, check_detail) in checks.items():
        _print_check(name, status, check_detail)
    print()
    gate = ("script", "audio", "thumbnails")
    passed = all(checks[name][0] == "PASS" for name in gate)
    print("RESULT: " + ("PASS" if passed else "FAIL") +
          " (gate: script + audio + thumbnails)")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
