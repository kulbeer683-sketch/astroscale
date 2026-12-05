"""Uploader agent (agent 11): YouTube Data API v3 resumable upload.

Uploads the finished video, sets the best thumbnail, and adds the video
to the configured playlist. When credentials are missing or the run is a
dry run, nothing is uploaded: the video and metadata are saved locally
and the exact next steps are logged. Quota errors are handled gracefully
(log + a Telegram alert flag in ctx) and never crash the pipeline.

After every upload the agent verifies the privacyStatus YouTube
actually applied (one videos.list call, 1 quota unit) and logs it, so a
video that comes back private when public was requested is never silent.
Every insert also sets paidProductPlacementDetails.hasPaidProductPlacement
explicitly to false (since 16 Nov 2026 it no longer defaults to false).
An expired/revoked refresh token (invalid_grant) is reported in plain
language — including the Testing-mode 7-day cause and the fix — instead
of a raw traceback.

Channel identity always comes from settings / the YouTube API at
runtime - nothing about any specific channel is hardcoded here.
"""

from __future__ import annotations

import json
import logging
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
    from src.utils import ensure_dir as _ensure_dir, save_json as _save_json
except Exception:  # pragma: no cover
    try:
        from utils import ensure_dir as _ensure_dir, save_json as _save_json
    except Exception:
        _ensure_dir = None
        _save_json = None

try:
    from src.utils import safe_filename as _safe_filename
except Exception:  # pragma: no cover
    try:
        from utils import safe_filename as _safe_filename
    except Exception:
        _safe_filename = None

try:
    from src.utils import today_str as _today_str
except Exception:  # pragma: no cover
    try:
        from utils import today_str as _today_str
    except Exception:
        _today_str = None

try:
    from src.viral_score import score_thumbnail as _score_thumbnail
except Exception:  # pragma: no cover
    try:
        from viral_score import score_thumbnail as _score_thumbnail
    except Exception:
        _score_thumbnail = None

if setup_logging is not None:
    try:
        logger = setup_logging(__name__)
    except Exception:
        logger = logging.getLogger(__name__)
else:
    logger = logging.getLogger(__name__)

YOUTUBE_UPLOAD_SCOPE = "https://www.googleapis.com/auth/youtube.upload"
YOUTUBE_SCOPES = [YOUTUBE_UPLOAD_SCOPE]
TOKEN_URI = "https://oauth2.googleapis.com/token"


def _safe_name(value: str, fallback: str = "video") -> str:
    if _safe_filename is not None:
        try:
            return _safe_filename(value)
        except Exception:
            pass
    cleaned = "".join(c if c.isalnum() or c in ("-", "_") else "-" for c in str(value or ""))
    return cleaned.strip("-") or fallback


def _today() -> str:
    if _today_str is not None:
        try:
            return str(_today_str())
        except Exception:
            pass
    from datetime import date

    return date.today().isoformat()


def _ensure(path: Path) -> Path:
    if _ensure_dir is not None:
        try:
            _ensure_dir(path)
        except Exception:
            path.mkdir(parents=True, exist_ok=True)
    else:
        path.mkdir(parents=True, exist_ok=True)
    return path


def _save(path: Path, data: dict) -> None:
    if _save_json is not None:
        try:
            _save_json(path, data)
            return
        except Exception:
            pass
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def _build_credentials(settings):
    """Build OAuth2 credentials from settings, or return None.

    Prefers ``youtube_token_json`` (a JSON string or a path to a JSON
    file with an authorized-user token), then falls back to
    client_id / client_secret / refresh_token.
    """
    if settings is None:
        return None
    try:
        from google.oauth2.credentials import Credentials
    except Exception:
        logger.warning("google-api-python-client is not installed; cannot build YouTube credentials.")
        return None

    token_json = getattr(settings, "youtube_token_json", None)
    if token_json:
        try:
            raw = str(token_json).strip()
            if raw.startswith("{"):
                info = json.loads(raw)
            else:
                info = json.loads(Path(raw).read_text(encoding="utf-8"))
            return Credentials.from_authorized_user_info(info, YOUTUBE_SCOPES)
        except Exception as exc:
            logger.warning("Could not parse youtube_token_json: %s", exc)

    refresh_token = getattr(settings, "youtube_refresh_token", None)
    client_id = getattr(settings, "youtube_client_id", None)
    client_secret = getattr(settings, "youtube_client_secret", None)
    if refresh_token and client_id and client_secret:
        return Credentials(
            token=None,
            refresh_token=refresh_token,
            token_uri=TOKEN_URI,
            client_id=client_id,
            client_secret=client_secret,
            scopes=YOUTUBE_SCOPES,
        )
    return None


def _pick(ctx: dict, *keys):
    for key in keys:
        value = ctx.get(key)
        if value not in (None, "", [], {}):
            return value
    return None


def _is_quota_error(exc: Exception) -> bool:
    text = str(exc).lower()
    status = getattr(getattr(exc, "resp", None), "status", None)
    return status == 403 and "quota" in text


# Plain-language error for a dead refresh token. Google OAuth consent
# screens left in Testing mode issue refresh tokens that expire after
# 7 days, so this is the single most likely upload failure a new user
# hits — it must say what happened and exactly how to fix it.
EXPIRED_TOKEN_MESSAGE = (
    "YouTube refresh token expired or revoked (invalid_grant). This usually "
    "means the Google Cloud OAuth consent screen is still in Testing mode, "
    "where refresh tokens expire after 7 days. Fix: in Google Cloud Console "
    "go to APIs & Services -> OAuth consent screen, publish the app to "
    "'In production' (see CONNECT_YOUTUBE.md Step 0), then re-run "
    "python scripts/connect_channel.py and replace YOUTUBE_REFRESH_TOKEN "
    "in .env and in GitHub Secrets."
)


def _is_expired_token_error(exc: Exception) -> bool:
    """True when an exception is a dead refresh token (invalid_grant)."""
    if "invalid_grant" in str(exc).lower():
        return True
    if type(exc).__name__ == "RefreshError":
        return True
    try:
        from google.auth.exceptions import RefreshError as _RefreshError

        if isinstance(exc, _RefreshError):
            return True
    except Exception:
        pass
    return False


def _insert_body(title: str, description: str, tags: list, category_id: str, privacy: str) -> dict:
    """videos.insert request body for one video (long video or Short)."""
    return {
        "snippet": {
            "title": title,
            "description": description,
            "tags": tags,
            "categoryId": category_id,
        },
        "status": {"privacyStatus": privacy, "selfDeclaredMadeForKids": False},
        # Since 16 Nov 2026 hasPaidProductPlacement no longer defaults to
        # false, so it must be set explicitly on every upload.
        "paidProductPlacementDetails": {"hasPaidProductPlacement": False},
    }


class UploaderAgent:
    """Resumable YouTube upload with thumbnail + playlist handling."""

    def __init__(self, settings):
        self.settings = settings

    def _has_youtube(self) -> bool:
        if self.settings is None:
            return False
        has_flag = getattr(self.settings, "has_youtube", None)
        if isinstance(has_flag, bool):
            return has_flag
        return bool(
            getattr(self.settings, "youtube_refresh_token", None)
            or getattr(self.settings, "youtube_token_json", None)
        )

    def _skip(self, ctx: dict, reason: str) -> dict:
        output_dir = Path(getattr(self.settings, "output_dir", "output"))
        videos_dir = _ensure(output_dir / "videos")
        metadata = ctx.get("metadata") if isinstance(ctx.get("metadata"), dict) else {}
        title = str(
            metadata.get("title") or _pick(ctx, "title", "topic") or "untitled-video"
        )
        stem = "{}-{}".format(_today(), _safe_name(title))
        metadata = {
            "title": title,
            "description": metadata.get("description")
            or _pick(ctx, "description", "metadata_description")
            or "",
            "tags": metadata.get("tags") or _pick(ctx, "tags") or [],
            "category_id": metadata.get("category_id", "27"),
            "privacy": getattr(self.settings, "upload_privacy", "public") or "public",
            "video_path": str(_pick(ctx, "video_path", "video_file") or ""),
            "thumbnail_path": str(
                _pick(ctx, "thumbnail_path", "thumbnail_best", "thumbnail_file") or ""
            ),
            "audio_path": str(_pick(ctx, "audio_path", "audio_file") or ""),
            "topic": _pick(ctx, "topic") or "",
            "skipped_reason": reason,
            "next_steps": (
                "1. Connect a channel: run python scripts/connect_channel.py "
                "(or the setup script) to generate a YouTube refresh token. "
                "2. Add YOUTUBE_CLIENT_ID, YOUTUBE_CLIENT_SECRET and "
                "YOUTUBE_REFRESH_TOKEN to the .env file / GitHub Secrets. "
                "3. Re-run the pipeline; the video in {} will upload on the next run.".format(videos_dir)
            ),
        }
        metadata_path = videos_dir / (stem + ".metadata.json")
        _save(metadata_path, metadata)
        logger.warning(
            "Upload skipped (%s). Video and metadata saved to %s. Next steps: %s",
            reason, metadata_path, metadata["next_steps"],
        )
        ctx["upload"] = {
            "skipped": True,
            "reason": reason,
            "metadata_path": str(metadata_path),
            "videos_dir": str(videos_dir),
            "next_steps": metadata["next_steps"],
        }
        return ctx

    def _best_thumbnail(self, ctx: dict):
        candidates = []
        listed = ctx.get("thumbnails") or []
        if isinstance(listed, list):
            candidates.extend(listed)
        single = _pick(ctx, "thumbnail_path", "thumbnail_best", "thumbnail_file")
        if single:
            candidates.append(single)
        existing = [c for c in candidates if c and Path(c).exists()]
        if not existing:
            return None
        concept = ctx.get("thumbnail") if isinstance(ctx.get("thumbnail"), dict) else {}
        if _score_thumbnail is not None and concept:
            try:
                if _score_thumbnail(concept) >= 70:
                    return existing[0]
            except Exception:
                pass
        # Prefer the largest file (usually the highest-quality render).
        return max(existing, key=lambda p: Path(p).stat().st_size)

    def _insert_video(self, youtube, video_path, title, description, tags, category_id, privacy) -> dict:
        """Insert one video and verify the privacy YouTube actually applied.

        Returns ``{"video_id", "url", "published_at", "privacy_requested",
        "privacy_actual", "privacy_verified"}``. The privacy check is one
        ``videos.list`` call (1 quota unit). A mismatch is logged loudly
        by the caller; a failed check leaves ``privacy_actual`` as None
        and never fails the upload itself.
        """
        from googleapiclient.http import MediaFileUpload

        media = MediaFileUpload(str(video_path), chunksize=1024 * 1024 * 8, resumable=True)
        request = youtube.videos().insert(
            part="snippet,status,paidProductPlacementDetails",
            body=_insert_body(title, description, tags, category_id, privacy),
            media_body=media,
        )
        response = None
        while response is None:
            _, response = request.next_chunk()
        video_id = response["id"]
        url = "https://www.youtube.com/watch?v={}".format(video_id)
        actual_privacy = None
        try:
            check = youtube.videos().list(part="status", id=video_id).execute()
            items = check.get("items", [])
            if items:
                actual_privacy = items[0].get("status", {}).get("privacyStatus")
        except Exception as exc:  # noqa: BLE001 - verification must not fail the upload
            logger.warning("Could not verify privacyStatus for %s: %s", video_id, exc)
        if actual_privacy is not None and actual_privacy != privacy:
            logger.error(
                "PRIVACY MISMATCH on %s: requested %r but YouTube reports %r.",
                video_id, privacy, actual_privacy,
            )
        logger.info(
            "Uploaded video %s -> %s (privacy: requested=%s actual=%s)",
            video_id, url, privacy, actual_privacy,
        )
        return {
            "video_id": video_id,
            "url": url,
            "published_at": response.get("snippet", {}).get("publishedAt", ""),
            "privacy_requested": privacy,
            "privacy_actual": actual_privacy,
            "privacy_verified": (actual_privacy == privacy) if actual_privacy else None,
        }

    def _upload(self, ctx: dict) -> dict:
        from googleapiclient.discovery import build
        from googleapiclient.errors import HttpError

        credentials = _build_credentials(self.settings)
        if credentials is None:
            return self._skip(ctx, "YouTube credentials could not be built from settings.")
        video_path = _pick(ctx, "video_path", "video_file")
        if not video_path or not Path(video_path).exists():
            ctx["upload"] = {"skipped": True, "reason": "Video file missing: {}".format(video_path)}
            logger.error("Upload aborted: video file missing: %s", video_path)
            return ctx

        metadata = ctx.get("metadata") if isinstance(ctx.get("metadata"), dict) else {}
        title = str(metadata.get("title") or _pick(ctx, "title", "topic") or "Untitled video")[:100]
        description = str(metadata.get("description") or _pick(ctx, "description") or "")[:5000]
        tags = list(metadata.get("tags") or _pick(ctx, "tags") or [])[:30]
        category_id = str(metadata.get("category_id") or "28")
        privacy = getattr(self.settings, "upload_privacy", "public") or "public"
        try:
            youtube = build("youtube", "v3", credentials=credentials)
            inserted = self._insert_video(
                youtube, video_path, title, description, tags, category_id, privacy
            )
            video_id = inserted["video_id"]
            url = inserted["url"]
            if inserted.get("privacy_actual") == "private" and privacy == "public":
                warning = (
                    "Uploaded video {} is PRIVATE on YouTube even though "
                    "'public' was requested. Check the OAuth consent screen "
                    "publishing state (CONNECT_YOUTUBE.md Step 0) and the "
                    "video in YouTube Studio.".format(video_id)
                )
                logger.error(warning)
                ctx["telegram_alert"] = warning

            thumbnail = self._best_thumbnail(ctx)
            if thumbnail:
                try:
                    youtube.thumbnails().set(
                        videoId=video_id,
                        media_body=MediaFileUpload(str(thumbnail), mimetype="image/jpeg"),
                    ).execute()
                    logger.info("Thumbnail set from %s", thumbnail)
                except HttpError as exc:
                    logger.warning("Setting thumbnail failed: %s", exc)

            playlist_id = getattr(self.settings, "youtube_playlist_id", None)
            if playlist_id:
                try:
                    youtube.playlistItems().insert(
                        part="snippet",
                        body={
                            "snippet": {
                                "playlistId": playlist_id,
                                "resourceId": {"kind": "youtube#video", "videoId": video_id},
                            }
                        },
                    ).execute()
                    logger.info("Added video %s to playlist %s", video_id, playlist_id)
                except HttpError as exc:
                    logger.warning("Adding to playlist failed: %s", exc)

            ctx["upload"] = {
                "video_id": video_id,
                "url": url,
                "published_at": inserted.get("published_at", ""),
                "title": title,
                "privacy_requested": privacy,
                "privacy_actual": inserted.get("privacy_actual"),
                "privacy_verified": inserted.get("privacy_verified"),
            }
            # Top-level aliases: the orchestrator and later agents read
            # these (previously only ctx["upload"] carried the id, so a
            # successful upload was recorded as "not uploaded" and
            # videos_uploaded in state.json never increased).
            ctx["video_id"] = video_id
            ctx["video_url"] = url
            ctx["upload_url"] = url
            ctx["uploaded"] = True
            return ctx
        except HttpError as exc:
            if _is_quota_error(exc):
                message = (
                    "YouTube API quota exceeded while uploading {!r}. "
                    "The video was not uploaded; it will be retried on the next run.".format(title)
                )
                logger.error(message)
                ctx["telegram_alert"] = message
                ctx["upload"] = {"skipped": True, "reason": "YouTube API quota exceeded."}
                return ctx
            logger.error("YouTube upload failed: %s", exc)
            ctx["upload"] = {"skipped": True, "reason": "YouTube upload failed: {}".format(exc)}
            return ctx
        except Exception as exc:
            if _is_expired_token_error(exc):
                logger.error(EXPIRED_TOKEN_MESSAGE)
                ctx["telegram_alert"] = EXPIRED_TOKEN_MESSAGE
                ctx["upload"] = {"skipped": True, "reason": EXPIRED_TOKEN_MESSAGE}
                return ctx
            logger.error("YouTube upload failed unexpectedly: %s", exc)
            ctx["upload"] = {"skipped": True, "reason": "Upload failed: {}".format(exc)}
            return ctx

    def _skip_shorts(self, ctx: dict, reason: str) -> dict:
        """Save Shorts metadata locally when the Shorts upload is skipped."""
        output_dir = Path(getattr(self.settings, "output_dir", "output"))
        videos_dir = _ensure(output_dir / "videos")
        shorts = ctx.get("shorts") or []
        metadata = {
            "date": _today(),
            "skipped_reason": reason,
            "shorts": [
                {"kind": s.get("kind"), "title": s.get("title"), "path": s.get("path")}
                for s in shorts
                if isinstance(s, dict)
            ],
            "next_steps": (
                "Connect a channel (python scripts/connect_channel.py) and add "
                "YOUTUBE_CLIENT_ID, YOUTUBE_CLIENT_SECRET and "
                "YOUTUBE_REFRESH_TOKEN to .env / GitHub Secrets. The Shorts in "
                "{} will upload on the next Shorts run.".format(videos_dir)
            ),
        }
        metadata_path = videos_dir / ("{}-shorts.metadata.json".format(_today()))
        _save(metadata_path, metadata)
        logger.warning("Shorts upload skipped (%s). Metadata saved to %s.", reason, metadata_path)
        ctx["shorts_upload"] = {
            "skipped": True,
            "reason": reason,
            "metadata_path": str(metadata_path),
        }
        return ctx

    def _short_description(self, ctx: dict, short: dict) -> str:
        """Description for one Short, linking back to the long video."""
        lines = [str(short.get("title") or "")]
        upload = ctx.get("upload") if isinstance(ctx.get("upload"), dict) else {}
        long_url = (
            upload.get("url")
            or ctx.get("video_url")
            or ctx.get("long_video_url")
            or ""
        )
        if long_url:
            lines.append("")
            lines.append("Watch the full video: {}".format(long_url))
        lines.append("")
        lines.append("#shorts")
        return "\n".join(lines)[:5000]

    def upload_shorts(self, ctx: dict) -> dict:
        """Upload the Shorts built by ShortsEditorAgent (one per slot run).

        Each Short is inserted with the same paid-placement + privacy
        handling as a long video. Sets ``ctx["shorts_upload"]`` and records
        the video id/url on each uploaded Short dict.
        """
        ctx = dict(ctx or {})
        shorts = [
            s for s in (ctx.get("shorts") or [])
            if isinstance(s, dict) and s.get("path")
        ]
        if not shorts:
            ctx["shorts_upload"] = {"skipped": True, "reason": "No Shorts files to upload."}
            logger.warning("Shorts upload skipped: no Shorts files in ctx.")
            return ctx
        if getattr(self.settings, "dry_run", False):
            return self._skip_shorts(ctx, "Dry run mode is enabled.")
        if not self._has_youtube():
            return self._skip_shorts(
                ctx,
                "No YouTube credentials configured (set YOUTUBE_CLIENT_ID, "
                "YOUTUBE_CLIENT_SECRET and YOUTUBE_REFRESH_TOKEN).",
            )
        from googleapiclient.discovery import build
        from googleapiclient.errors import HttpError

        credentials = _build_credentials(self.settings)
        if credentials is None:
            return self._skip_shorts(ctx, "YouTube credentials could not be built from settings.")
        privacy = getattr(self.settings, "upload_privacy", "public") or "public"
        niche = str(ctx.get("niche") or getattr(self.settings, "niche", "space") or "space")
        uploaded = []
        try:
            youtube = build("youtube", "v3", credentials=credentials)
            for short in shorts:
                path = short.get("path")
                if not path or not Path(path).exists():
                    short["error"] = "Short file missing: {}".format(path)
                    continue
                title = str(short.get("title") or "Short")[:100]
                inserted = self._insert_video(
                    youtube, path, title,
                    self._short_description(ctx, short),
                    ["shorts", niche, "space"], "28", privacy,
                )
                short["video_id"] = inserted["video_id"]
                short["url"] = inserted["url"]
                short["privacy_actual"] = inserted.get("privacy_actual")
                uploaded.append(short)
                logger.info(
                    "Uploaded Short (%s) %s -> %s",
                    short.get("kind"), inserted["video_id"], inserted["url"],
                )
        except Exception as exc:
            if _is_expired_token_error(exc):
                logger.error(EXPIRED_TOKEN_MESSAGE)
                ctx["telegram_alert"] = EXPIRED_TOKEN_MESSAGE
                ctx["shorts_upload"] = {
                    "skipped": True, "reason": EXPIRED_TOKEN_MESSAGE, "uploaded": uploaded,
                }
                return ctx
            if _is_quota_error(exc):
                message = (
                    "YouTube API quota exceeded while uploading Shorts. "
                    "The Shorts were not uploaded; they will be retried on the next run."
                )
                logger.error(message)
                ctx["telegram_alert"] = message
                ctx["shorts_upload"] = {
                    "skipped": True, "reason": "YouTube API quota exceeded.", "uploaded": uploaded,
                }
                return ctx
            logger.error("Shorts upload failed: %s", exc)
            ctx["shorts_upload"] = {
                "skipped": True,
                "reason": "Shorts upload failed: {}".format(exc),
                "uploaded": uploaded,
            }
            return ctx
        ctx["shorts_uploaded"] = uploaded
        ctx["shorts_upload"] = {
            "uploaded": [
                {"kind": s.get("kind"), "video_id": s.get("video_id"), "url": s.get("url")}
                for s in uploaded
            ],
            "count": len(uploaded),
        }
        return ctx

    def run(self, ctx: dict) -> dict:
        ctx = dict(ctx or {})
        if ctx.get("qa_passed") is False:
            logger.error("Upload blocked: QA did not pass.")
            return self._skip(ctx, "Blocked by QA gate (qa_passed is False).")
        if getattr(self.settings, "dry_run", False):
            return self._skip(ctx, "Dry run mode is enabled.")
        if not self._has_youtube():
            return self._skip(
                ctx,
                "No YouTube credentials configured (set YOUTUBE_CLIENT_ID, "
                "YOUTUBE_CLIENT_SECRET and YOUTUBE_REFRESH_TOKEN).",
            )
        return self._upload(ctx)
