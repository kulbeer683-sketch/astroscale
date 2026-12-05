"""Viral packaging scorer for the Autopilot YouTuber pipeline.

Scores a video title, a thumbnail concept and the combined package on a
0-100 scale. Pure functions, no network access, no secrets.

Scoring model
-------------
Title (100 pts): under 50 chars, a number, an extreme verb, a curiosity
word, a clear promise, and a power/emotion word.
Thumbnail (100 pts): a hero object, 0-3 words, saturated colours and
high contrast.
Package: 60% title + 40% thumbnail.
"""

from __future__ import annotations

import re

try:
    from src.utils import clamp as _utils_clamp
except Exception:  # pragma: no cover - utils provided by a sibling module
    try:
        from utils import clamp as _utils_clamp
    except Exception:
        _utils_clamp = None


def _clamp(value, low, high):
    if _utils_clamp is not None:
        try:
            return _utils_clamp(value, low, high)
        except Exception:
            pass
    return max(low, min(high, value))


EXTREME_VERBS = (
    "survived", "survive", "survives", "last", "built", "build", "vs",
    "versus", "secret", "impossible", "deadly", "final", "destroyed",
    "destroy", "escaped", "escape", "shocking", "insane", "terrifying",
    "unbelievable", "trapped", "stranded", "abandoned",
)

CURIOSITY_WORDS = (
    "why", "how", "what", "secret", "truth", "hidden", "never", "nobody",
    "no one", "actually", "really", "mystery", "finally", "revealed",
    "nobody tells you", "they don't want",
)

PROMISE_WORDS = (
    "explained", "guide", "in minutes", "step by step", "beginner",
    "complete", "everything", "learn", "understand", "exactly",
    "simple", "visual", "breakdown",
)

POWER_WORDS = (
    "amazing", "incredible", "mind-blowing", "mindblowing", "epic",
    "ultimate", "crazy", "wild", "extreme", "first", "only", "biggest",
    "smallest", "fastest", "closest", "largest", "deepest", "hottest",
)


def _word_set(text: str) -> set:
    return set(re.findall(r"[a-z0-9]+", (text or "").lower()))


def _contains_phrase(text_lower: str, phrases) -> bool:
    return any(p in text_lower for p in phrases)


def score_title(title) -> int:
    """Score a video title from 0 to 100.

    Rewards short titles (<50 chars), numbers, extreme verbs, curiosity
    words, a clear promise and power words.
    """
    if not title or not str(title).strip():
        return 0
    title = str(title).strip()
    lower = title.lower()
    words = _word_set(title)
    score = 0

    # Length: short titles win on YouTube; over 100 chars gets truncated.
    length = len(title)
    if length < 20:
        score += 8
    elif length < 50:
        score += 20
    elif length <= 70:
        score += 12
    elif length <= 100:
        score += 5

    # A number makes a title concrete ("7 Things", "3 Billion Years").
    if re.search(r"\d", title):
        score += 15

    # Extreme verbs / stakes words.
    if words & set(EXTREME_VERBS) or _contains_phrase(lower, (" vs ", " vs. ")):
        score += 20

    # Curiosity gap.
    if words & set(CURIOSITY_WORDS):
        score += 20

    # Promise clarity: the viewer knows exactly what they will get.
    if _contains_phrase(lower, PROMISE_WORDS):
        score += 15

    # Power / emotion words.
    if words & set(POWER_WORDS):
        score += 10

    return int(_clamp(score, 0, 100))


def _concept_words(concept: dict) -> int:
    """Return the number of words on the thumbnail concept."""
    if not isinstance(concept, dict):
        return 0
    if "word_count" in concept:
        try:
            return int(concept["word_count"])
        except (TypeError, ValueError):
            pass
    words = concept.get("words")
    if isinstance(words, (list, tuple)):
        return len(words)
    text = concept.get("text") or concept.get("overlay_text") or ""
    if isinstance(text, str) and text.strip():
        return len(text.split())
    return 0


def _concept_bool(concept: dict, *keys) -> bool:
    for key in keys:
        value = concept.get(key)
        if isinstance(value, bool):
            return value
        if isinstance(value, str) and value.strip().lower() in ("yes", "true", "high", "saturated"):
            return True
    return False


def score_thumbnail(concept: dict) -> int:
    """Score a thumbnail concept dict from 0 to 100.

    Expected keys (all optional): ``hero_object`` (str), ``words`` (list)
    or ``text``/``word_count``, ``saturated_colours`` / ``saturated_colors``
    (bool), ``contrast`` ("high"/"medium"/"low").
    """
    if not isinstance(concept, dict) or not concept:
        return 0
    score = 0

    # A single clear hero object the eye lands on first.
    hero = concept.get("hero_object") or concept.get("hero") or concept.get("subject")
    if isinstance(hero, str) and hero.strip():
        score += 30

    # 0-3 words is ideal; more words shrink to unreadable at small sizes.
    word_count = _concept_words(concept)
    if word_count <= 3:
        score += 25
    elif word_count <= 5:
        score += 12

    # Saturated colours pop in a feed of muted thumbnails.
    if _concept_bool(concept, "saturated_colours", "saturated_colors", "saturated"):
        score += 25
    elif isinstance(concept.get("palette"), (list, tuple)) and concept["palette"]:
        score += 10

    # High contrast between subject, text and background.
    contrast = str(concept.get("contrast") or "").strip().lower()
    if contrast in ("high", "strong", "very high"):
        score += 20
    elif contrast in ("medium", "moderate"):
        score += 10

    return int(_clamp(score, 0, 100))


def score_package(title, concept: dict) -> int:
    """Score a title + thumbnail package from 0 to 100.

    Weighted 60% title, 40% thumbnail: a great title cannot rescue a
    weak thumbnail, and vice versa.
    """
    title_score = score_title(title)
    thumb_score = score_thumbnail(concept)
    combined = round(0.6 * title_score + 0.4 * thumb_score)
    return int(_clamp(combined, 0, 100))
