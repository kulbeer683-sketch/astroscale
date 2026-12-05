"""Orchestrator — runs every agent in order, one video per run.

Pipeline order (each step in try/except, with retry and a Telegram alert
on failure when a reporter is available):
    trend_hunter -> competitor_watcher (best-effort) -> researcher
    -> packaging -> director (early check, advisory: it cannot approve
                 yet because QA has not run) -> scriptwriter
    -> voiceover -> video_editor -> shorts_editor -> thumbnail -> seo
    -> qa (failure here STOPS the run — nothing is uploaded)
    -> director (final verdict, after QA — an explicit NOT APPROVED
                 verdict also STOPS the run, so a weak package is
                 never uploaded)
    -> uploader (skipped in dry-run / without YouTube credentials;
                 video + metadata are saved locally instead)
    -> analytics (best-effort) -> monetization -> best_time
    -> telegram_reporter -> comment_engagement (best-effort)
    -> director (final verdict, re-confirmed and logged)

Agents are imported lazily inside :meth:`Orchestrator.run` so a missing
optional dependency in one agent cannot break the whole pipeline, and so
this module still imports (and compiles) before every agent file exists:
a missing agent module is replaced by a stub that logs and passes the
context through unchanged.

Shorts-only mode (SHORTS_ONLY=1, see :meth:`Orchestrator._run_shorts_only`):
the shorts.yml workflow does NOT build a new long video. It loads
data/latest_episode.json — the script/scenes saved by the daily
long-video run — cuts ONE Short for the current slot (18:00 UTC hook,
21:00 UTC fact, 00:00 UTC CTA) and uploads it. No new topic is consumed.

Agent contract: ``AgentClass(settings)`` then ``run(ctx: dict) -> dict``
(returning the updated context).
"""

from __future__ import annotations

import importlib
import os
import time
import traceback
from pathlib import Path
from typing import Any, Optional

from config.settings import Settings
from src.utils import (
    ensure_dir,
    load_json,
    redact_secrets,
    retry,
    save_json,
    setup_logging,
    today_str,
)

logger = setup_logging("orchestrator")

# (step name, module, class) in pipeline order. The director is handled
# separately: once early (right after packaging) and once at the end.
_AGENT_SPECS = [
    ("trend_hunter", "src.agents.trend_hunter", "TrendHunterAgent"),
    ("competitor_watcher", "src.agents.competitor_watcher", "CompetitorWatcherAgent"),
    ("researcher", "src.agents.researcher", "ResearcherAgent"),
    ("packaging", "src.agents.packaging", "PackagingAgent"),
    ("scriptwriter", "src.agents.scriptwriter", "ScriptwriterAgent"),
    ("voiceover", "src.agents.voiceover", "VoiceoverAgent"),
    ("video_editor", "src.agents.video_editor", "VideoEditorAgent"),
    ("shorts_editor", "src.agents.shorts_editor", "ShortsEditorAgent"),
    ("thumbnail", "src.agents.thumbnail", "ThumbnailAgent"),
    ("seo", "src.agents.seo", "SEOAgent"),
    ("qa", "src.agents.qa", "QAAgent"),
    ("uploader", "src.agents.uploader", "UploaderAgent"),
    ("analytics", "src.agents.analytics", "AnalyticsAgent"),
    ("monetization", "src.agents.monetization", "MonetizationAgent"),
    ("best_time", "src.agents.best_time", "BestTimeAgent"),
    ("telegram_reporter", "src.agents.telegram_reporter", "TelegramReporterAgent"),
    ("comment_engagement", "src.agents.comment_engagement", "CommentEngagementAgent"),
]

# Steps whose failure must not fail the whole run.
BEST_EFFORT_STEPS = {"competitor_watcher", "analytics", "comment_engagement"}

# Steps before QA in the main sequence (director runs after packaging).
_PRE_QA = {
    "trend_hunter", "competitor_watcher", "researcher", "packaging",
    "scriptwriter", "voiceover", "video_editor", "shorts_editor",
    "thumbnail", "seo",
}


def _load_agent(module_name: str, class_name: str, settings: Settings):
    """Import one agent class; return a pass-through stub if unavailable.

    The stub keeps the pipeline (and ``py_compile`` of this module) working
    before other workers have finished their agent files, and logs clearly
    so a stubbed step is never mistaken for a real one.
    """
    try:
        module = importlib.import_module(module_name)
        cls = getattr(module, class_name)
        return cls(settings)
    except Exception as exc:  # noqa: BLE001 - any import problem -> stub
        logger.warning(
            "Agent %s.%s unavailable (%s) — using pass-through stub.",
            module_name,
            class_name,
            redact_secrets(str(exc)),
        )

        class _StubAgent:
            def __init__(self, _settings: Settings) -> None:
                self.settings = _settings

            def run(self, ctx: dict) -> dict:
                logger.warning(
                    "Stub agent %s.%s: passing context through unchanged.",
                    module_name,
                    class_name,
                )
                ctx.setdefault("stubbed_agents", []).append(
                    f"{module_name}.{class_name}"
                )
                return ctx

        return _StubAgent(settings)


def _topic_title(ctx: dict) -> Optional[str]:
    """Extract the topic title from ctx, where topic may be a dict or str."""
    topic = ctx.get("topic")
    if isinstance(topic, dict):
        title = topic.get("title")
        return str(title) if title else None
    if isinstance(topic, str) and topic:
        return topic
    title = ctx.get("topic_title") or ctx.get("title")
    return str(title) if title else None


class Orchestrator:
    """Run the full one-video pipeline and write the run report."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.log = setup_logging("orchestrator")

    # -- helpers ---------------------------------------------------------
    def _alert(self, ctx: dict, message: str) -> None:
        """Best-effort Telegram alert via the reporter agent, if available."""
        try:
            reporter = _load_agent(
                "src.agents.telegram_reporter", "TelegramReporterAgent", self.settings
            )
            alert_ctx = dict(ctx)
            alert_ctx["alert_message"] = message
            alert_ctx["report_text"] = message
            reporter.run(alert_ctx)
        except Exception as exc:  # noqa: BLE001 - alerting must never crash a run
            self.log.warning("Telegram alert failed: %s", redact_secrets(str(exc)))

    def _execute_agent(self, name: str, module_name: str, class_name: str, ctx: dict) -> dict:
        agent = _load_agent(module_name, class_name, self.settings)

        @retry(max_attempts=3, delay=2.0)
        def _call() -> dict:
            result = agent.run(ctx)
            return result if isinstance(result, dict) else ctx

        return _call()

    # -- Shorts-only mode (SHORTS_ONLY=1) ----------------------------------
    def _short_slot(self) -> str:
        """Which Short this run publishes, by UTC hour.

        Shorts are cut from the latest long video (data/latest_episode.json,
        written by the daily long-video run): 18:00 UTC -> hook,
        21:00 UTC -> fact, 00:00 UTC -> CTA. SHORT_SLOT overrides the hour.
        """
        override = os.environ.get("SHORT_SLOT", "").strip().lower()
        if override in ("hook", "fact", "cta"):
            return override
        hour = time.gmtime().tm_hour
        if 17 <= hour < 20:
            return "hook"
        if 20 <= hour < 23:
            return "fact"
        return "cta"

    def _load_latest_episode(self) -> dict:
        path = self.settings.data_dir / "latest_episode.json"
        data = load_json(path, {}) or {}
        if not isinstance(data, dict) or not data.get("scenes"):
            return {}
        return data

    def _save_latest_episode(self, ctx: dict) -> None:
        """Persist today's script/scenes so later Shorts runs can cut from them.

        Only the text is stored (scenes, facts, titles, ids) — no media —
        so the file stays small enough to commit back to the repo.
        """
        script = ctx.get("script") if isinstance(ctx.get("script"), dict) else {}
        scenes = script.get("scenes") or []
        if not scenes:
            return
        research = ctx.get("research") if isinstance(ctx.get("research"), dict) else {}
        facts = [
            f.get("text", "")
            for f in (research.get("facts", []) or [])
            if isinstance(f, dict) and f.get("text")
        ]
        upload = ctx.get("upload") if isinstance(ctx.get("upload"), dict) else {}
        topic = ctx.get("topic") if isinstance(ctx.get("topic"), dict) else {}
        episode = {
            "date": ctx.get("date_str") or today_str(self.settings.timezone),
            "niche": ctx.get("niche") or self.settings.niche,
            "topic": _topic_title(ctx),
            "title": ctx.get("title") or script.get("title") or "",
            "slug": str(topic.get("slug") or ""),
            "hook": str(script.get("hook", "") or ""),
            "scenes": scenes,
            "facts": facts,
            "audio_path": ctx.get("audio_path") or "",
            "video_path": ctx.get("video_path") or "",
            "video_id": upload.get("video_id") or ctx.get("video_id") or "",
            "video_url": upload.get("url") or ctx.get("video_url") or "",
        }
        try:
            save_json(self.settings.data_dir / "latest_episode.json", episode)
            self.log.info("Saved latest episode for Shorts runs (%d scenes).", len(scenes))
        except Exception as exc:  # noqa: BLE001 - episode save must not fail a run
            self.log.warning("Could not save latest episode: %s", redact_secrets(str(exc)))

    def _short_segment_scenes(self, scenes: list, kind: str) -> list:
        """Scene slice for one Short kind (same boundaries as ShortsEditorAgent)."""
        try:
            agent = _load_agent("src.agents.shorts_editor", "ShortsEditorAgent", self.settings)
            segments = agent._segments(scenes, {"title": "", "hook": ""}, {"facts": []})
            for seg_kind, _title, _hook, seg_scenes, _dur in segments:
                if seg_kind == kind:
                    return list(seg_scenes)
        except Exception as exc:  # noqa: BLE001 - fall back to the first scenes
            self.log.warning("Could not pick Short segment scenes: %s", redact_secrets(str(exc)))
        return list(scenes[:3])

    def _run_shorts_only(self, ctx: dict, today: str, started: float) -> dict:
        """Cut and upload ONE Short from the latest long video.

        Triggered by SHORTS_ONLY=1 (shorts.yml). Never builds a new long
        video and never consumes a new topic: the Short comes from the
        script scenes saved by the daily long-video run in
        data/latest_episode.json. If no episode exists yet (the daily run
        has not succeeded), the run skips cleanly instead of failing.
        """
        timings: dict[str, float] = {}
        steps: dict[str, str] = {}
        error: Optional[str] = None
        kind = self._short_slot()
        episode = self._load_latest_episode()

        def _finish(success: bool, summary: str) -> dict:
            report = self._build_report(ctx, today, started, timings, steps, success, error, False, False)
            report["shorts_only"] = True
            report["shorts_slot"] = kind
            report["shorts"] = ctx.get("shorts", [])
            report["shorts_upload"] = ctx.get("shorts_upload")
            report["summary"] = summary
            self._save_report(report, today, suffix="-shorts-{}".format(kind))
            return report

        if not episode:
            summary = (
                "Shorts skipped: no long-video episode yet "
                "(data/latest_episode.json has no scenes). The daily long-video "
                "run writes it; the first Shorts slot runs after it."
            )
            self.log.warning(summary)
            steps["shorts"] = "skipped (no episode yet)"
            return _finish(True, summary)

        state = load_json(self.settings.data_dir / "state.json", {}) or {}
        published = [p for p in (state.get("shorts_published") or []) if isinstance(p, dict)]
        if any(p.get("date") == today and p.get("kind") == kind for p in published):
            summary = "Short '{}' for {} was already published today — skipping to avoid a duplicate.".format(kind, today)
            self.log.info(summary)
            steps["shorts"] = "skipped (already published)"
            return _finish(True, summary)

        scenes = list(episode.get("scenes") or [])
        title = str(episode.get("title") or episode.get("topic") or "space")
        ctx.update({
            "topic": {"title": episode.get("topic") or title, "slug": episode.get("slug") or title},
            "script": {"title": title, "hook": episode.get("hook", ""), "scenes": scenes},
            "research": {"facts": [{"text": f} for f in (episode.get("facts") or [])]},
            "long_video_id": episode.get("video_id") or "",
            "long_video_url": episode.get("video_url") or "",
        })
        audio_path = episode.get("audio_path") or ""
        if audio_path and Path(audio_path).exists():
            ctx["audio_path"] = audio_path
        else:
            # The episode audio lives on the daily run's runner, not this
            # one: re-synthesise just this Short's narration with the
            # normal voiceover agent (Edge-TTS first, free).
            self.log.info("Episode audio not on this runner; synthesising Short narration.")
            try:
                voice_ctx = dict(ctx)
                voice_ctx["topic"] = {
                    "title": title,
                    "slug": "{}-short-{}".format(episode.get("slug") or "episode", kind),
                }
                voice_ctx["script"] = {
                    "title": title,
                    "hook": episode.get("hook", ""),
                    "scenes": self._short_segment_scenes(scenes, kind),
                }
                agent = _load_agent("src.agents.voiceover", "VoiceoverAgent", self.settings)
                result = agent.run(voice_ctx)
                if isinstance(result, dict) and result.get("audio_path"):
                    ctx["audio_path"] = result["audio_path"]
                    self.log.info("Short narration ready via %s.", result.get("audio_engine"))
            except Exception as exc:  # noqa: BLE001 - Shorts work without narration audio
                self.log.warning(
                    "Short narration failed (%s); continuing without audio.",
                    redact_secrets(str(exc)),
                )

        ctx["short_kinds"] = [kind]
        t0 = time.monotonic()
        try:
            agent = _load_agent("src.agents.shorts_editor", "ShortsEditorAgent", self.settings)
            updated = agent.run(ctx)
            if isinstance(updated, dict):
                ctx.update(updated)
            timings["shorts_editor"] = round(time.monotonic() - t0, 2)
            steps["shorts_editor"] = "ok"
        except Exception as exc:  # noqa: BLE001 - render failure ends the run
            timings["shorts_editor"] = round(time.monotonic() - t0, 2)
            steps["shorts_editor"] = "failed"
            error = "Shorts render failed: {}".format(redact_secrets(str(exc)))
            self.log.error(error)
            return _finish(False, "Shorts run FAILED: {}".format(error))

        built = [s for s in (ctx.get("shorts") or []) if isinstance(s, dict) and s.get("path")]
        if not built:
            error = "Shorts editor produced no Short file."
            self.log.error(error)
            return _finish(False, "Shorts run FAILED: {}".format(error))

        t0 = time.monotonic()
        try:
            uploader = _load_agent("src.agents.uploader", "UploaderAgent", self.settings)
            updated = uploader.upload_shorts(ctx)
            if isinstance(updated, dict):
                ctx.update(updated)
            timings["uploader"] = round(time.monotonic() - t0, 2)
            steps["uploader"] = "ok"
        except Exception as exc:  # noqa: BLE001 - upload failure ends the run
            timings["uploader"] = round(time.monotonic() - t0, 2)
            steps["uploader"] = "failed"
            error = "Shorts upload failed: {}".format(redact_secrets(str(exc)))
            self.log.error(error)
            return _finish(False, "Shorts run FAILED: {}".format(error))

        uploaded = [s for s in (ctx.get("shorts") or []) if isinstance(s, dict) and s.get("video_id")]
        if uploaded and not ctx.get("dry_run"):
            state = load_json(self.settings.data_dir / "state.json", {}) or {}
            state.setdefault("shorts_published", [])
            for short in uploaded:
                state["shorts_published"].append({
                    "date": today,
                    "kind": short.get("kind") or kind,
                    "video_id": short.get("video_id"),
                    "url": short.get("url"),
                    "title": short.get("title"),
                })
            try:
                save_json(self.settings.data_dir / "state.json", state)
            except Exception as exc:  # noqa: BLE001 - state write must not fail a run
                self.log.warning("Could not update shorts state: %s", redact_secrets(str(exc)))

        if ctx.get("dry_run"):
            summary = "Shorts dry run: '{}' Short built (upload skipped).".format(kind)
        elif uploaded:
            summary = "Short '{}' uploaded: {}.".format(kind, uploaded[0].get("url"))
        else:
            reason = (ctx.get("shorts_upload") or {}).get("reason", "no credentials")
            summary = "Short '{}' built and saved locally (upload skipped: {}).".format(kind, reason)
        return _finish(True, summary)

    # -- main entry ------------------------------------------------------
    def run(self, ctx: Optional[dict] = None) -> dict:
        ctx = dict(ctx or {})
        ctx.setdefault("niche", self.settings.niche)
        ctx.setdefault("dry_run", self.settings.dry_run)
        ctx.setdefault("date_str", today_str(self.settings.timezone))
        ctx.setdefault("settings_summary", self.settings.summary_for_log())
        started = time.monotonic()
        today = today_str(self.settings.timezone)
        timings: dict[str, float] = {}
        steps: dict[str, str] = {}
        error: Optional[str] = None
        qa_passed = False
        uploaded = False

        def _do_step(name: str, module_name: str, class_name: str) -> bool:
            """Run one step; True = ok, False = failed (already logged)."""
            step_started = time.monotonic()
            try:
                updated = self._execute_agent(name, module_name, class_name, ctx)
                ctx.update(updated)
            except Exception as exc:  # noqa: BLE001 - per-step guard
                timings[name] = round(time.monotonic() - step_started, 2)
                steps[name] = "failed"
                detail = redact_secrets(str(exc))
                self.log.error("Step %s failed after %.1fs: %s", name, timings[name], detail)
                self._alert(ctx, f"Autopilot YouTuber: step '{name}' failed: {detail}")
                if name in BEST_EFFORT_STEPS:
                    self.log.warning("Best-effort step %s failed — continuing.", name)
                    return True
                return False
            timings[name] = round(time.monotonic() - step_started, 2)
            steps[name] = "ok"
            self.log.info("Step %s ok in %.1fs.", name, timings[name])
            return True

        # --- Shorts-only mode (SHORTS_ONLY=1, shorts.yml) --------------
        # Cuts ONE Short from the latest long video instead of building a
        # new long video. See _run_shorts_only for the full explanation.
        if ctx.get("shorts_only") or os.environ.get("SHORTS_ONLY", "").strip().lower() in (
            "1", "true", "yes", "y", "on",
        ):
            return self._run_shorts_only(ctx, today, started)

        # --- main sequence up to and including QA -----------------------
        specs = {name: (mod, cls) for name, mod, cls in _AGENT_SPECS}
        for name in [
            "trend_hunter", "competitor_watcher", "researcher", "packaging",
        ]:
            if not _do_step(name, *specs[name]):
                error = f"step '{name}' failed"
                break
        else:
            # Director: early approval, right after packaging.
            # The director writes ctx["director"] = {"approved": bool,
            # "verdict": str, "reasons": [...]}. Its verdict is advisory
            # at this stage — it can never fully approve before QA has run
            # (approval requires qa_passed is True) — so a NOT APPROVED
            # early verdict is logged, not a stop. The only hard stop in
            # this pipeline is the QA gate below.
            if not _do_step("director", "src.agents.director", "DirectorAgent"):
                error = "step 'director' (early approval) failed"
            else:
                director = ctx.get("director")
                if isinstance(director, dict):
                    ctx["director_approved"] = bool(director.get("approved"))
                    ctx["director_verdict"] = str(director.get("verdict", ""))
                else:
                    ctx["director_approved"] = ctx.get("director_approved")
                    ctx["director_verdict"] = str(
                        ctx.get("director_verdict", "") or ""
                    )
                self.log.info(
                    "Director early verdict: approved=%s verdict=%s",
                    ctx.get("director_approved"),
                    ctx.get("director_verdict") or "unspecified",
                )

        if error is None:
            for name in ["scriptwriter", "voiceover", "video_editor", "shorts_editor", "thumbnail", "seo"]:
                if not _do_step(name, *specs[name]):
                    error = f"step '{name}' failed"
                    break

        if error is None:
            # QA gate: a QA failure STOPS the run — nothing is uploaded.
            if not _do_step("qa", *specs["qa"]):
                error = "QA failed — upload blocked"
            else:
                qa_result = ctx.get("qa_result", ctx.get("qa_passed", True))
                qa_passed = qa_result not in (False, "fail", "failed", "rejected")
                if not qa_passed:
                    error = "QA reported failure — upload blocked"
                    self.log.error("QA gate failed — stopping before upload.")

        if error is None:
            # Director gate (final verdict, after QA): the director can
            # only approve once QA has passed, so this is the first point
            # where its verdict is meaningful — the early check above
            # runs before QA and can never approve. An explicit
            # NOT APPROVED verdict STOPS the run, so a weak package
            # (viral score < 70, missing hook, bad thumbnail contrast)
            # is never uploaded. A missing verdict (e.g. a stubbed
            # director agent) is logged and does not block, so a missing
            # agent cannot silently cancel a run; only an explicit
            # rejection blocks.
            if not _do_step("director", "src.agents.director", "DirectorAgent"):
                error = "Director step failed — upload blocked"
            else:
                gate_director = ctx.get("director")
                if isinstance(gate_director, dict):
                    ctx["director_approved"] = bool(gate_director.get("approved"))
                    ctx["director_verdict"] = str(gate_director.get("verdict", ""))
                    self.log.info(
                        "Director gate verdict: approved=%s verdict=%s",
                        ctx.get("director_approved"),
                        ctx.get("director_verdict") or "unspecified",
                    )
                    if not ctx["director_approved"]:
                        reasons = gate_director.get("reasons") or []
                        detail = "; ".join(str(r) for r in reasons) or ctx.get("director_verdict") or "no reason given"
                        error = f"Director did not approve — upload blocked: {detail}"
                        self.log.error("Director gate failed — stopping before upload.")
                else:
                    self.log.warning(
                        "Director returned no verdict — proceeding on the QA pass alone."
                    )

        # --- upload (or local save) --------------------------------------
        if error is None:
            if ctx.get("dry_run") or ctx.get("skip_upload"):
                steps["uploader"] = "skipped (dry-run)"
                timings["uploader"] = 0.0
                self.log.info("Dry-run / skip-upload: saving video + metadata locally instead of uploading.")
                ctx["upload_skipped"] = True
                ctx["upload_skipped_reason"] = "dry_run" if ctx.get("dry_run") else "skip_upload"
            elif not self.settings.has_youtube:
                steps["uploader"] = "skipped (no YouTube credentials)"
                timings["uploader"] = 0.0
                self.log.warning(
                    "No YouTube credentials — saving video + metadata locally. "
                    "Run python scripts/connect_channel.py to connect a channel."
                )
                ctx["upload_skipped"] = True
                ctx["upload_skipped_reason"] = "no_youtube_credentials"
            else:
                if not _do_step("uploader", *specs["uploader"]):
                    error = "step 'uploader' failed"
                else:
                    uploaded = bool(ctx.get("video_id") or ctx.get("uploaded") or ctx.get("upload_url"))

        # --- post-upload steps (best-effort where marked) ----------------
        if error is None:
            for name in ["analytics", "monetization", "best_time", "telegram_reporter", "comment_engagement"]:
                _do_step(name, *specs[name])

        # --- director: final verdict, always attempted -------------------
        try:
            _do_step("director", "src.agents.director", "DirectorAgent")
            final_director = ctx.get("director")
            if isinstance(final_director, dict):
                ctx["director_approved"] = bool(final_director.get("approved"))
                ctx["director_verdict"] = str(final_director.get("verdict", ""))
                self.log.info(
                    "Director final verdict: approved=%s verdict=%s",
                    ctx.get("director_approved"),
                    ctx.get("director_verdict") or "unspecified",
                )
        except Exception as exc:  # noqa: BLE001 - final verdict must not fail a run
            self.log.warning("Final director verdict failed: %s", redact_secrets(str(exc)))

        # --- state + report ----------------------------------------------
        success = error is None
        if success and not ctx.get("shorts_only"):
            # Save today's script/scenes so the Shorts runs (SHORTS_ONLY=1)
            # can cut their Short from this episode instead of building
            # a new long video.
            self._save_latest_episode(ctx)
        self._update_state(ctx, today, success, uploaded)
        report = self._build_report(ctx, today, started, timings, steps, success, error, qa_passed, uploaded)
        report_path = self._save_report(report, today)
        report["report_path"] = str(report_path)
        if not success:
            self._alert(ctx, f"Autopilot YouTuber run {today} FAILED: {redact_secrets(error or 'unknown error')}")
        return report

    # -- state / report ----------------------------------------------------
    def _update_state(self, ctx: dict, today: str, success: bool, uploaded: bool) -> None:
        state_path = self.settings.data_dir / "state.json"
        state = load_json(state_path, {}) or {}
        state.setdefault("done_topics", [])
        state.setdefault("videos_uploaded", 0)
        state.setdefault("total_watch_minutes", 0)
        state.setdefault("subscribers", 0)
        topic = _topic_title(ctx)
        if success and topic and topic not in state["done_topics"]:
            state["done_topics"].append(topic)
        if success:
            state["last_run"] = today
        if uploaded:
            state["videos_uploaded"] = int(state.get("videos_uploaded", 0)) + 1
        # Analytics may update these; only accept numeric values.
        for key in ("total_watch_minutes", "subscribers"):
            value = ctx.get(key)
            if isinstance(value, (int, float)):
                state[key] = value
        try:
            save_json(state_path, state)
        except Exception as exc:  # noqa: BLE001 - state write must not fail a run
            self.log.warning("Could not update state file: %s", redact_secrets(str(exc)))

    def _build_report(self, ctx, today, started, timings, steps, success, error, qa_passed, uploaded) -> dict:
        topic = _topic_title(ctx)
        return {
            "date": today,
            "niche": self.settings.niche,
            "topic": topic,
            "success": success,
            "error": redact_secrets(error) if error else None,
            "qa_passed": qa_passed,
            "qa_report": ctx.get("qa_report"),
            "director_approved": ctx.get("director_approved"),
            "director_verdict": ctx.get("director_verdict"),
            "uploaded": uploaded,
            "upload_skipped": bool(ctx.get("upload_skipped")),
            "upload_skipped_reason": ctx.get("upload_skipped_reason"),
            "video_id": ctx.get("video_id"),
            "video_url": ctx.get("video_url") or ctx.get("upload_url"),
            "title": ctx.get("title") or ctx.get("video_title"),
            "steps": steps,
            "timings_seconds": timings,
            "total_seconds": round(time.monotonic() - started, 2),
            "stubbed_agents": ctx.get("stubbed_agents", []),
            "summary": (
                f"{'Uploaded' if uploaded else 'Built (not uploaded)'} "
                f"'{topic or 'untitled'}' in {self.settings.niche} "
                f"— {'success' if success else 'FAILED: ' + (error or '')}"
            ),
        }

    def _save_report(self, report: dict, today: str, suffix: str = "") -> Path:
        reports_dir = ensure_dir(self.settings.output_dir / "reports")
        path = reports_dir / "{}{}.json".format(today, suffix)
        try:
            save_json(path, report)
        except Exception as exc:  # noqa: BLE001 - report write must not fail a run
            self.log.warning("Could not save run report: %s", redact_secrets(str(exc)))
        return path
