"""Comment engagement agent (agent 18): best-effort community replies.

Lists the top comments on the latest video and drafts replies (template
+ AI when an OpenAI key is configured). Drafts are returned in
``ctx["comment_drafts"]`` for HUMAN REVIEW. Replies are NEVER posted
automatically: posting only happens when ``ctx["auto_reply"]`` is
explicitly True. Without YouTube credentials, empty drafts are returned
and nothing crashes.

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

if setup_logging is not None:
    try:
        logger = setup_logging(__name__)
    except Exception:
        logger = logging.getLogger(__name__)
else:
    logger = logging.getLogger(__name__)

COMMENT_SCOPE = "https://www.googleapis.com/auth/youtube.force-ssl"
MAX_COMMENTS = 10

REPLY_TEMPLATES = [
    "Thanks for watching! {hook} What part would you like us to go deeper on next?",
    "Great question - {hook} We are covering exactly that in an upcoming video, stay tuned!",
    "Appreciate you! {hook} If you enjoyed this, the next video goes even further.",
]


def _build_credentials(settings):
    """Build OAuth2 credentials with the comment scope, or return None."""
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
            return Credentials.from_authorized_user_info(info, [COMMENT_SCOPE])
        except Exception as exc:
            logger.warning("Could not parse youtube_token_json: %s", exc)
    refresh_token = getattr(settings, "youtube_refresh_token", None)
    client_id = getattr(settings, "youtube_client_id", None)
    client_secret = getattr(settings, "youtube_client_secret", None)
    if refresh_token and client_id and client_secret:
        return Credentials(
            token=None,
            refresh_token=refresh_token,
            token_uri="https://oauth2.googleapis.com/token",
            client_id=client_id,
            client_secret=client_secret,
            scopes=[COMMENT_SCOPE],
        )
    return None


class CommentEngagementAgent:
    """Draft (never auto-post) replies to the latest video's top comments."""

    def __init__(self, settings):
        self.settings = settings

    def _latest_video_id(self, ctx: dict):
        upload = ctx.get("upload") or {}
        if isinstance(upload, dict) and upload.get("video_id"):
            return upload["video_id"]
        if ctx.get("video_id"):
            return ctx["video_id"]
        try:
            state_path = Path(getattr(self.settings, "data_dir", "data")) / "state.json"
            if state_path.exists():
                state = json.loads(state_path.read_text(encoding="utf-8"))
                if isinstance(state, dict) and state.get("last_video_id"):
                    return state["last_video_id"]
        except Exception as exc:
            logger.debug("Could not read last video id: %s", exc)
        return None

    def _ai_reply(self, comment_text: str, topic: str):
        """Draft a reply with OpenAI when a key exists; None on any failure."""
        api_key = getattr(self.settings, "openai_api_key", None) if self.settings else None
        if not api_key:
            return None
        try:
            from openai import OpenAI

            client = OpenAI(api_key=api_key)
            response = client.chat.completions.create(
                model="gpt-4o-mini",
                messages=[
                    {
                        "role": "system",
                        "content": (
                            "You reply to YouTube comments for an educational space "
                            "channel. Be warm, brief (under 40 words), accurate, "
                            "and invite the viewer to watch the next video. Never "
                            "invent facts or links."
                        ),
                    },
                    {
                        "role": "user",
                        "content": "Video topic: {}. Comment: {}".format(topic, comment_text),
                    },
                ],
                max_tokens=120,
                temperature=0.7,
            )
            text = (response.choices[0].message.content or "").strip()
            return text or None
        except Exception as exc:
            logger.warning("AI reply draft failed, using template: %s", exc)
            return None

    def _template_reply(self, comment_text: str, index: int) -> str:
        hook = "Great point!"
        lowered = comment_text.lower()
        if "?" in comment_text:
            hook = "Great question!"
        elif any(w in lowered for w in ("love", "amazing", "awesome", "great video")):
            hook = "Thank you so much!"
        template = REPLY_TEMPLATES[index % len(REPLY_TEMPLATES)]
        return template.format(hook=hook)

    def run(self, ctx: dict) -> dict:
        ctx = dict(ctx or {})
        credentials = _build_credentials(self.settings)
        if credentials is None:
            logger.warning("No YouTube credentials; comment engagement skipped.")
            ctx["comment_drafts"] = []
            ctx["comment_engagement"] = {"skipped": True, "reason": "No YouTube credentials."}
            return ctx

        video_id = self._latest_video_id(ctx)
        if not video_id:
            logger.warning("No latest video id; comment engagement skipped.")
            ctx["comment_drafts"] = []
            ctx["comment_engagement"] = {"skipped": True, "reason": "No latest video id."}
            return ctx

        try:
            from googleapiclient.discovery import build

            youtube = build("youtube", "v3", credentials=credentials)
            response = youtube.commentThreads().list(
                part="snippet",
                videoId=video_id,
                maxResults=MAX_COMMENTS,
                order="relevance",
                textFormat="plainText",
            ).execute()
        except Exception as exc:
            logger.warning("Listing comments failed: %s", exc)
            ctx["comment_drafts"] = []
            ctx["comment_engagement"] = {"skipped": True, "reason": "Could not list comments: {}".format(exc)}
            return ctx

        topic = str(ctx.get("topic") or "this video")
        drafts = []
        for index, item in enumerate(response.get("items", [])):
            snippet = item.get("snippet", {}).get("topLevelComment", {}).get("snippet", {})
            comment_id = item.get("snippet", {}).get("topLevelComment", {}).get("id", "")
            comment_text = snippet.get("textDisplay", "") or ""
            author = snippet.get("authorDisplayName", "viewer")
            if not comment_text:
                continue
            reply = self._ai_reply(comment_text, topic) or self._template_reply(comment_text, index)
            drafts.append(
                {
                    "comment_id": comment_id,
                    "author": author,
                    "comment": comment_text,
                    "draft_reply": reply,
                    "needs_review": True,
                }
            )

        posted = []
        if ctx.get("auto_reply") is True and drafts:
            for draft in drafts:
                try:
                    result = youtube.comments().insert(
                        part="snippet",
                        body={
                            "snippet": {
                                "parentId": draft["comment_id"],
                                "textOriginal": draft["draft_reply"],
                            }
                        },
                    ).execute()
                    posted.append(result.get("id", ""))
                    logger.info("Posted reply to comment %s", draft["comment_id"])
                except Exception as exc:
                    logger.warning("Posting reply failed for %s: %s", draft["comment_id"], exc)
        elif drafts:
            logger.info(
                "%d comment drafts ready for human review; nothing auto-posted.",
                len(drafts),
            )

        ctx["comment_drafts"] = drafts
        ctx["comment_engagement"] = {
            "video_id": video_id,
            "drafts": len(drafts),
            "posted": posted,
            "auto_reply": bool(ctx.get("auto_reply") is True),
        }
        return ctx
