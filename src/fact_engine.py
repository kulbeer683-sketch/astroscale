"""Fact verification engine.

Checks factual claims against two live, key-free sources:

* Wikipedia search API - the primary source for general claims.
* NASA Image and Video Library API - a supplementary source for
  space / astronomy claims (no API key required).

Every claim comes back as ``{"text": str, "source": str, "verified": bool}``.
Claims that cannot be corroborated are flagged ``verified: False`` so the
pipeline can drop them instead of publishing invented facts. Nothing here
crashes on missing keys or network failures: a failed lookup simply
leaves the claim unverified.
"""

from __future__ import annotations

import logging
import re

try:
    import requests
except Exception:  # pragma: no cover - requests is a pinned dependency
    requests = None

logger = logging.getLogger(__name__)

REQUEST_TIMEOUT = 10
USER_AGENT = "AutopilotYouTuber/1.0 (fact verification; contact: channel owner)"

WIKIPEDIA_SEARCH_URL = "https://en.wikipedia.org/w/api.php"
NASA_SEARCH_URL = "https://images-api.nasa.gov/search"

_STOPWORDS = {
    "about", "after", "again", "before", "because", "being", "between",
    "could", "earth", "every", "first", "found", "from", "have", "into",
    "known", "large", "light", "like", "made", "many", "more", "most",
    "much", "only", "other", "over", "same", "should", "since", "some",
    "space", "such", "than", "that", "their", "there", "these", "thing",
    "things", "think", "this", "those", "through", "under", "until",
    "very", "water", "what", "when", "where", "which", "while", "with",
    "within", "without", "would", "years", "year",
}


def _keywords(text: str, limit: int = 6) -> list:
    words = re.findall(r"[a-z][a-z\-]{3,}", (text or "").lower())
    seen = []
    for word in words:
        if word not in _STOPWORDS and word not in seen:
            seen.append(word)
        if len(seen) >= limit:
            break
    return seen


def _stem(word: str) -> str:
    return word[:6] if len(word) > 6 else word


def _match_count(keywords, haystack: str) -> int:
    haystack = haystack.lower()
    return sum(1 for word in keywords if _stem(word) in haystack)


def _wikipedia_check(topic: str, keywords) -> tuple:
    """Return (verified, source_url) using the Wikipedia search API."""
    if requests is None:
        return False, ""
    query = " ".join([topic] + list(keywords[:4])).strip()
    if not query:
        return False, ""
    try:
        response = requests.get(
            WIKIPEDIA_SEARCH_URL,
            params={
                "action": "query",
                "list": "search",
                "srsearch": query,
                "srlimit": 5,
                "format": "json",
            },
            headers={"User-Agent": USER_AGENT},
            timeout=REQUEST_TIMEOUT,
        )
        response.raise_for_status()
        results = response.json().get("query", {}).get("search", [])
    except Exception as exc:
        logger.warning("Wikipedia fact check failed for %r: %s", query, exc)
        return False, ""
    if not results:
        return False, ""
    haystack = " ".join(
        (r.get("title", "") + " " + re.sub(r"<[^>]+>", " ", r.get("snippet", "")))
        for r in results
    )
    matches = _match_count(keywords, haystack)
    topic_words = [w for w in re.findall(r"[a-z]{4,}", topic.lower()) if w not in _STOPWORDS]
    topic_hit = any(_stem(w) in haystack.lower() for w in topic_words)
    verified = matches >= 2 or (matches >= 1 and topic_hit)
    title = results[0].get("title", "")
    source = (
        "https://en.wikipedia.org/wiki/" + title.replace(" ", "_")
        if title
        else "https://en.wikipedia.org/w/index.php?search=" + query.replace(" ", "+")
    )
    return verified, source


def _nasa_check(keywords) -> tuple:
    """Return (verified, source_url) using the NASA image library API."""
    if requests is None or not keywords:
        return False, ""
    query = " ".join(keywords[:3])
    try:
        response = requests.get(
            NASA_SEARCH_URL,
            params={"q": query, "media_type": "image", "page_size": 5},
            headers={"User-Agent": USER_AGENT},
            timeout=REQUEST_TIMEOUT,
        )
        response.raise_for_status()
        items = response.json().get("collection", {}).get("items", [])
    except Exception as exc:
        logger.warning("NASA fact check failed for %r: %s", query, exc)
        return False, ""
    for item in items:
        data = (item.get("data") or [{}])[0]
        haystack = (data.get("title", "") + " " + data.get("description", "")).lower()
        if _match_count(keywords, haystack) >= 1:
            href = data.get("nasa_id", "")
            source = (
                "https://images.nasa.gov/details-" + href
                if href
                else "https://images.nasa.gov/"
            )
            return True, source
    return False, ""


def verify_facts(topic, facts) -> list:
    """Verify each fact against Wikipedia (then NASA as a fallback).

    ``facts`` may be strings or dicts with a ``text``/``fact`` key.
    Returns a list of ``{"text": str, "source": str, "verified": bool}``.
    Unverified entries are flagged, never silently kept: callers must
    drop every entry with ``verified`` set to False before publishing.
    """
    topic = str(topic or "").strip()
    checked = []
    for fact in facts or []:
        if isinstance(fact, dict):
            text = str(fact.get("text") or fact.get("fact") or "").strip()
        else:
            text = str(fact or "").strip()
        if not text:
            continue
        keywords = _keywords(text)
        verified, source = _wikipedia_check(topic, keywords)
        if not verified:
            nasa_verified, nasa_source = _nasa_check(keywords)
            if nasa_verified:
                verified, source = True, nasa_source
        if not source:
            source = "https://en.wikipedia.org/w/index.php?search=" + (
                topic.replace(" ", "+") if topic else "space"
            )
        checked.append({"text": text, "source": source, "verified": bool(verified)})
    return checked


def fact_score(facts) -> int:
    """Return a 0-100 score: the percentage of facts that verified.

    Accepts the output of :func:`verify_facts` (dicts with a ``verified``
    key) or raw strings (counted as unverified). An empty list scores 0:
    a video with no verifiable facts earns no trust.
    """
    facts = list(facts or [])
    if not facts:
        return 0
    verified = 0
    for fact in facts:
        if isinstance(fact, dict):
            if fact.get("verified"):
                verified += 1
        # Plain strings carry no verification evidence.
    return int(round(100.0 * verified / len(facts)))
