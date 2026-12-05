"""Director agent (agent 17): the final creative decision.

Checks the package before upload: viral score >= 70, script hook
present, thumbnail contrast OK, and QA passed. Returns
``ctx["director"] = {"approved": bool, "verdict": str, "reasons": [...]}``.

A rejection is a decision, not a crash: reasons are logged and returned
so the orchestrator can block the upload — a package the director
rejects after QA is never published. A QA failure always blocks approval.
"""

from __future__ import annotations

import logging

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
    from src.viral_score import score_package as _score_package
except Exception:  # pragma: no cover
    try:
        from viral_score import score_package as _score_package
    except Exception:
        _score_package = None

if setup_logging is not None:
    try:
        logger = setup_logging(__name__)
    except Exception:
        logger = logging.getLogger(__name__)
else:
    logger = logging.getLogger(__name__)

MIN_VIRAL_SCORE = 70


class DirectorAgent:
    """Final creative gate: approve or reject the video package."""

    def __init__(self, settings):
        self.settings = settings

    def _viral_score(self, ctx: dict) -> int:
        score = ctx.get("viral_score")
        if isinstance(score, (int, float)):
            return int(score)
        package = ctx.get("package_score")
        if isinstance(package, (int, float)):
            return int(package)
        if _score_package is not None:
            try:
                concept = ctx.get("thumbnail") if isinstance(ctx.get("thumbnail"), dict) else {}
                return int(_score_package(ctx.get("title") or "", concept))
            except Exception as exc:
                logger.warning("Viral scoring failed in director: %s", exc)
        return 0

    def _hook_present(self, ctx: dict) -> bool:
        if ctx.get("hook"):
            return True
        script = ctx.get("script") or ctx.get("script_text") or ""
        if isinstance(script, dict):
            script = script.get("full_text", "") or ""
        opening = str(script)[:600].lower()
        markers = ("imagine", "what if", "ever wondered", "have you ever", "?", "in this video")
        return any(marker in opening for marker in markers)

    def _thumbnail_contrast_ok(self, ctx: dict) -> bool:
        if ctx.get("thumbnail_contrast_ok") is not None:
            return bool(ctx.get("thumbnail_contrast_ok"))
        concept = ctx.get("thumbnail")
        if isinstance(concept, dict):
            contrast = str(concept.get("contrast") or "").strip().lower()
            if contrast:
                return contrast in ("high", "strong", "very high", "medium", "moderate")
        qa = ctx.get("qa_report") or {}
        stages = qa.get("stages", {}) if isinstance(qa, dict) else {}
        video_stage = stages.get("video", {}) if isinstance(stages, dict) else {}
        # If QA passed the video stage, a thumbnail file exists; treat
        # contrast as acceptable unless the concept says otherwise.
        return bool(video_stage.get("passed"))

    def run(self, ctx: dict) -> dict:
        ctx = dict(ctx or {})
        reasons = []

        viral_score = self._viral_score(ctx)
        if viral_score >= MIN_VIRAL_SCORE:
            reasons.append("Viral score {} meets the {} threshold.".format(viral_score, MIN_VIRAL_SCORE))
        else:
            reasons.append(
                "Viral score {} is below the {} threshold: strengthen the title "
                "or thumbnail before publishing.".format(viral_score, MIN_VIRAL_SCORE)
            )

        if self._hook_present(ctx):
            reasons.append("Script hook present.")
        else:
            reasons.append("Script hook missing: opening does not grab attention.")

        if self._thumbnail_contrast_ok(ctx):
            reasons.append("Thumbnail contrast OK.")
        else:
            reasons.append("Thumbnail contrast not OK: raise subject/background contrast.")

        qa_passed = ctx.get("qa_passed")
        if qa_passed is True:
            reasons.append("QA passed.")
        elif qa_passed is False:
            reasons.append("QA FAILED: upload is blocked until QA passes.")
        else:
            reasons.append("QA has not run yet: run QA before publishing.")

        approved = (
            viral_score >= MIN_VIRAL_SCORE
            and self._hook_present(ctx)
            and self._thumbnail_contrast_ok(ctx)
            and qa_passed is True
        )
        verdict = (
            "APPROVED - package is ready to publish."
            if approved
            else "NOT APPROVED - fix the issues above, then re-run the director."
        )
        ctx["director"] = {
            "approved": approved,
            "verdict": verdict,
            "reasons": reasons,
            "viral_score": viral_score,
        }
        if approved:
            logger.info("Director approved %r (viral score %d).", ctx.get("title") or ctx.get("topic"), viral_score)
        else:
            logger.warning("Director did NOT approve: %s", "; ".join(reasons))
        return ctx
