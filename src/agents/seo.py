"""SEOAgent — titles, description, tags, category and playlist.

Title stays under 50 chars (truncated safely at a word boundary).
Description: hook + 3 chapters with timestamps + sources + the
AI-disclosure line + CTA + next-video line. Tags total at most 500
chars. Category is "28" (Science & Technology). Playlist handling:
reuse a playlist id already in ctx when present, otherwise leave it
unset (None) — the uploader creates or selects one at upload time.
AI is tried first when a key exists; otherwise a template is used.

Channel-identity rule: this module contains no channel name or channel id.
Any channel identity comes from ``settings.youtube_channel_id`` (empty by
default) or from the YouTube API at runtime. The description CTA is
generic and names no channel.
"""

from __future__ import annotations

import logging
import re

try:
    from config.settings import Settings, load_settings
except Exception:  # pragma: no cover
    Settings = None  # type: ignore

    def load_settings():  # type: ignore
        return None

try:
    from src.utils import clamp, setup_logging
except Exception:  # pragma: no cover
    def setup_logging(name=None):  # type: ignore
        return logging.getLogger(name or __name__)

    def clamp(value, lo, hi):  # type: ignore
        return max(lo, min(hi, value))

try:
    import google.generativeai as genai  # type: ignore
except Exception:  # pragma: no cover
    genai = None

try:
    from groq import Groq  # type: ignore
except Exception:  # pragma: no cover
    Groq = None

try:
    from openai import OpenAI  # type: ignore
except Exception:  # pragma: no cover
    OpenAI = None

logger = setup_logging(__name__)

CATEGORY_ID = "28"  # Science & Technology
MAX_TITLE_LEN = 49
MAX_TAGS_LEN = 500
DISCLOSURE = (
    "This video uses AI-assisted narration and visuals; "
    "footage is public-domain / licensed stock."
)

STOPWORDS = {
    "the", "a", "an", "and", "or", "of", "in", "on", "to", "is", "are",
    "was", "were", "it", "its", "this", "that", "with", "for", "by",
    "from", "as", "at", "what", "just", "found", "hiding", "inside",
}


def _clean_text(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def _truncate_title(title: str, limit: int = MAX_TITLE_LEN) -> str:
    title = _clean_text(title)
    if len(title) <= limit:
        return title
    cut = title[:limit].rsplit(" ", 1)[0].strip()
    return cut or title[:limit].strip()


def _keywords(text: str) -> list:
    words = re.findall(r"[A-Za-z]{3,}", str(text or "").lower())
    seen, out = set(), []
    for word in words:
        if word not in STOPWORDS and word not in seen:
            seen.add(word)
            out.append(word)
    return out


class SEOAgent:
    """Build upload-ready metadata for the video."""

    def __init__(self, settings):
        self.settings = settings
        self.logger = logger
        self.language = getattr(settings, "language", "en") or "en"
        self.niche = getattr(settings, "niche", "space") or "space"
        self.gemini_api_key = getattr(settings, "gemini_api_key", "") or ""
        self.groq_api_key = getattr(settings, "groq_api_key", "") or ""
        self.openai_api_key = getattr(settings, "openai_api_key", "") or ""
        self.openai_model = getattr(settings, "openai_model", "") or "gpt-4o-mini"

    def _ai_description(self, title: str, hook: str, chapters: list, sources: list) -> str:
        """Try AI for the description body; return '' when unavailable."""
        prompt = (
            f"Write a compelling YouTube description (120-180 words) for a video titled {title!r}. "
            f"Hook: {hook}. Chapters: {', '.join(c.get('label', '') for c in chapters)}. "
            "Keep it factual, curious, and free of invented claims. No channel name."
        )
        if self.gemini_api_key and genai is not None:
            try:
                genai.configure(api_key=self.gemini_api_key)
                resp = genai.GenerativeModel("gemini-1.5-flash").generate_content(prompt)
                text = _clean_text(getattr(resp, "text", "") or "")
                if len(text) > 80:
                    return text
            except Exception as exc:
                self.logger.warning("Gemini SEO failed: %s", exc)
        if self.groq_api_key and Groq is not None:
            try:
                client = Groq(api_key=self.groq_api_key)
                resp = client.chat.completions.create(
                    model="llama-3.3-70b-versatile",
                    messages=[{"role": "user", "content": prompt}],
                    temperature=0.7,
                    max_tokens=800,
                )
                text = _clean_text(resp.choices[0].message.content or "")
                if len(text) > 80:
                    return text
            except Exception as exc:
                self.logger.warning("Groq SEO failed: %s", exc)
        if self.openai_api_key and OpenAI is not None:
            try:
                client = OpenAI(api_key=self.openai_api_key)
                resp = client.chat.completions.create(
                    model=self.openai_model,
                    messages=[{"role": "user", "content": prompt}],
                    temperature=0.7,
                    max_tokens=800,
                )
                text = _clean_text(resp.choices[0].message.content or "")
                if len(text) > 80:
                    return text
            except Exception as exc:
                self.logger.warning("OpenAI SEO failed: %s", exc)
        return ""

    def _build_tags(self, topic: dict, research: dict, trend: dict) -> list:
        ordered: list = []
        seen = set()

        def add(tag: str):
            tag = _clean_text(tag).lower()
            if tag and tag not in seen:
                seen.add(tag)
                ordered.append(tag)

        for keyword in (topic.get("keywords", []) or []):
            add(keyword)
        for keyword in (trend.get("keywords", []) or []):
            add(keyword)
        for keyword in _keywords(topic.get("title", "")):
            add(keyword)
        for keyword in _keywords(research.get("topic", "")):
            add(keyword)
        add(self.niche)
        for extra in ("space", "nasa", "science", "universe", "astronomy", "space facts"):
            add(extra)
        # Enforce the 500-char total (comma-joined) limit.
        tags: list = []
        total = 0
        for tag in ordered:
            extra_len = len(tag) + (2 if tags else 0)  # ", " separator
            if total + extra_len > MAX_TAGS_LEN:
                break
            tags.append(tag)
            total += extra_len
        return tags

    def _build_description(self, title: str, hook: str, chapters: list,
                           sources: list, next_title: str | None) -> str:
        body = self._ai_description(title, hook, chapters, sources)
        if not body:
            body = (
                f"{hook} In this video, we break down the discovery in plain language — "
                "the evidence, the scale, and the one answer that reframes the whole story. "
                "Watch to the end for the payoff."
            )
        lines = [body, ""]
        lines.append("CHAPTERS:")
        shown = chapters[:3] if chapters else []
        if not shown:
            shown = [
                {"time": "0:00", "label": "The promise"},
                {"time": "3:00", "label": "The spectacle"},
                {"time": "6:00", "label": "Going deeper"},
            ]
        for chapter in shown:
            lines.append(f"{chapter.get('time', '0:00')} - {chapter.get('label', '')}")
        lines.append("")
        lines.append("SOURCES:")
        for source in (sources or ["https://en.wikipedia.org/", "https://images.nasa.gov/"]):
            lines.append(str(source))
        lines.append("")
        lines.append(DISCLOSURE)
        lines.append("")
        lines.append(
            "If this blew your mind, subscribe and turn on notifications so you never "
            "miss the next discovery."
        )
        if next_title:
            lines.append(f"Next video: {_clean_text(next_title)}")
        else:
            lines.append("Next video: another space discovery, coming soon.")
        return "\n".join(lines)

    def run(self, ctx: dict) -> dict:
        ctx = dict(ctx or {})
        topic = ctx.get("topic") or {}
        research = ctx.get("research") or {}
        packaging = ctx.get("packaging") or {}
        script = ctx.get("script") or {}
        trend = ctx.get("trend") or {}

        title = _truncate_title(
            str(packaging.get("best_title") or topic.get("title") or research.get("topic") or "space")
        )
        hook = str(research.get("hook") or script.get("hook") or title)
        chapters = list(script.get("chapters", []) or [])
        sources = list(research.get("sources", []) or [])
        tags = self._build_tags(topic, research, trend)

        # Playlist: reuse an id already present in ctx (set by the uploader
        # or a previous run); otherwise leave unset for upload time.
        playlist_id = ctx.get("playlist_id") or (ctx.get("metadata") or {}).get("playlist_id")
        playlist_id = str(playlist_id) if playlist_id else None

        description = self._build_description(
            title, hook, chapters, sources, next_title=None
        )
        # Keep the description within YouTube's 5000-char limit.
        if len(description) > 4900:
            description = description[:4897].rsplit(" ", 1)[0].strip() + "..."

        metadata = {
            "title": title,
            "description": description,
            "tags": tags,
            "tags_string": ", ".join(tags),
            "category_id": CATEGORY_ID,
            "playlist_id": playlist_id,
            "language": self.language,
            "privacy": getattr(self.settings, "upload_privacy", "public") or "public",
        }
        ctx["metadata"] = metadata
        # Top-level aliases other agents expect: the uploader reads
        # ctx["title"] / ctx["description"] / ctx["tags"] directly.
        ctx["title"] = metadata["title"]
        ctx["description"] = metadata["description"]
        ctx["tags"] = metadata["tags"]
        self.logger.info(
            "SEO complete: title %r (%d chars), %d tags (%d chars), category %s.",
            title, len(title), len(tags), len(metadata["tags_string"]), CATEGORY_ID,
        )
        return ctx
