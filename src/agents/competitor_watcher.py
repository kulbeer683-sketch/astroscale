"""Competitor watcher (agent 16): learn winning patterns, never copy.

This agent is fully generic: it works for ANY channel and contains no
channel names, channel IDs or user-specific data anywhere. It watches
what is trending for generic topic searches in the configured niche
(e.g. "space documentary", "black hole explained") by reading public
YouTube search pages, extracts PATTERNS from the trending titles
(numbers, questions, "explained", "vs", curiosity words), and suggests
fresh topic ideas built from trending keywords.

Titles are never copied verbatim and never stored in ctx: only
pattern descriptions and paraphrased topic ideas are returned.
"""

from __future__ import annotations

import html as html_lib
import json
import logging
import re
from pathlib import Path
from urllib.parse import quote_plus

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

YOUTUBE_SEARCH_URL = "https://www.youtube.com/results?search_query={}"
REQUEST_TIMEOUT = 10
USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"
MAX_TITLES_PER_QUERY = 5

# Generic topic searches only - no channel names, no channel IDs.
QUERY_TEMPLATES = [
    "{niche} documentary",
    "{niche} explained",
    "how the universe works",
    "black hole explained",
    "universe mysteries",
    "astronomy for beginners",
    "latest space discovery",
    "Mars exploration",
    "James Webb telescope discoveries",
    "cosmos explained",
]

TITLE_PATTERN_RULES = [
    ("has_number", re.compile(r"\d"), "Titles with a number"),
    ("question", re.compile(r"\?"), "Titles phrased as a question"),
    ("versus", re.compile(r"\bvs\.?\b", re.I), "Titles with a versus / comparison angle"),
    ("explained", re.compile(r"\bexplained\b", re.I), "Titles promising a clear explanation"),
    ("what_if", re.compile(r"\bwhat if\b", re.I), "Titles opening with 'What if'"),
    ("how", re.compile(r"^how\b", re.I), "Titles opening with 'How'"),
    ("why", re.compile(r"^why\b", re.I), "Titles opening with 'Why'"),
    ("secret", re.compile(r"\bsecret\b", re.I), "Titles using a secret / hidden angle"),
    ("survived", re.compile(r"\bsurviv\w*\b", re.I), "Titles using a survival angle"),
    ("biggest", re.compile(r"\b(biggest|largest|most|first|only)\b", re.I), "Titles using a superlative"),
]

_KEYWORD_STOPWORDS = {
    "the", "and", "for", "with", "that", "this", "from", "about", "into",
    "your", "you", "are", "was", "were", "what", "when", "would", "could",
    "video", "watch", "space", "universe",
}


def _extract_titles(page_html: str) -> list:
    """Pull video titles out of a YouTube search page (best effort)."""
    titles = []
    for match in re.finditer(r'"title":\{"runs":\[\{"text":"((?:[^"\\]|\\.)*)"', page_html):
        try:
            text = bytes(match.group(1), "utf-8").decode("unicode_escape")
        except Exception:
            text = match.group(1)
        text = html_lib.unescape(text).strip()
        if text and text not in titles and len(text) <= 100:
            titles.append(text)
    return titles[:MAX_TITLES_PER_QUERY]


def _detect_patterns(titles: list) -> list:
    total = len(titles)
    if total == 0:
        return []
    counts = {}
    for key, pattern, _label in TITLE_PATTERN_RULES:
        counts[key] = sum(1 for t in titles if pattern.search(t))
    patterns = []
    for key, _pattern, label in TITLE_PATTERN_RULES:
        count = counts.get(key, 0)
        if count >= max(2, total // 4):
            patterns.append(
                "{}: {} of {} trending titles use it - consider it for packaging.".format(
                    label, count, total
                )
            )
    if not patterns:
        patterns.append(
            "No single title pattern dominates right now; mix a number, a "
            "question or an 'explained' promise to stand out."
        )
    return patterns


def _suggest_topics(titles: list, niche: str, used_topics) -> list:
    used = {str(t).lower() for t in (used_topics or [])}
    keyword_counts = {}
    for title in titles:
        for word in re.findall(r"[a-z][a-z\-]{3,}", title.lower()):
            if word not in _KEYWORD_STOPWORDS:
                keyword_counts[word] = keyword_counts.get(word, 0) + 1
    top_keywords = sorted(keyword_counts, key=lambda w: keyword_counts[w], reverse=True)
    suggestions = []
    seen = set()
    for keyword in top_keywords:
        topic = "What {} reveals about {}".format(keyword, niche)
        if topic.lower() in seen or topic.lower() in used:
            continue
        seen.add(topic.lower())
        suggestions.append(topic)
        if len(suggestions) >= 5:
            break
    if len(suggestions) < 3:
        for keyword in top_keywords[:3]:
            topic = "The untold story of {} in {}".format(keyword, niche)
            if topic.lower() not in seen:
                seen.add(topic.lower())
                suggestions.append(topic)
    return suggestions[:5]


class CompetitorWatcherAgent:
    """Watch trending topic searches and report patterns + topic ideas."""

    def __init__(self, settings):
        self.settings = settings

    def _queries(self) -> list:
        niche = str(getattr(self.settings, "niche", None) or "space").strip() or "space"
        return [template.format(niche=niche) for template in QUERY_TEMPLATES]

    def _fetch_titles(self, query: str) -> list:
        if requests is None:
            return []
        try:
            response = requests.get(
                YOUTUBE_SEARCH_URL.format(quote_plus(query)),
                headers={"User-Agent": USER_AGENT},
                timeout=REQUEST_TIMEOUT,
            )
            response.raise_for_status()
            return _extract_titles(response.text)
        except Exception as exc:
            logger.warning("Competitor search failed for %r: %s", query, exc)
            return []

    def run(self, ctx: dict) -> dict:
        ctx = dict(ctx or {})
        used_topics = []
        state = ctx.get("state") or {}
        if isinstance(state, dict):
            used_topics = state.get("used_topics", []) or []
        used_topics.extend(ctx.get("used_topics", []) or [])
        if self.settings is not None:
            try:
                state_path = Path(getattr(self.settings, "data_dir", "data")) / "state.json"
                if state_path.exists():
                    stored = json.loads(state_path.read_text(encoding="utf-8"))
                    if isinstance(stored, dict):
                        used_topics.extend(stored.get("used_topics", []) or [])
            except Exception as exc:
                logger.debug("Could not read used topics: %s", exc)

        all_titles = []
        checked = 0
        for query in self._queries():
            titles = self._fetch_titles(query)
            if titles:
                checked += 1
                all_titles.extend(titles)
        # Never store or return raw titles: patterns and ideas only.
        niche = str(getattr(self.settings, "niche", None) or "space")
        if all_titles:
            patterns = _detect_patterns(all_titles)
            topics = _suggest_topics(all_titles, niche, used_topics)
        else:
            logger.warning("No competitor search results; using generic fallback patterns.")
            patterns = [
                "Titles with a number: trending titles commonly use one - consider it for packaging.",
                "Titles promising a clear explanation: 'explained' angles perform steadily in this niche.",
            ]
            topics = [
                "What the latest discoveries reveal about {}".format(niche),
                "The untold story of the biggest mystery in {}".format(niche),
                "How {} actually works, explained simply".format(niche),
            ]
        ctx["competitors"] = {
            "channels_checked": checked,
            "searches_checked": len(self._queries()),
            "winning_patterns": patterns,
            "suggested_topics": topics,
        }
        logger.info(
            "Competitor watch: %d trending searches checked, %d patterns, %d topic ideas.",
            checked, len(patterns), len(topics),
        )
        return ctx
