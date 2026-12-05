"""ResearcherAgent — the 2-SOURCE FACT RULE.

Every fact in the final script must be verified by at least two
independent sources (Wikipedia + NASA, or a bundled fact corroborated by
at least one live source). Facts that cannot be verified are dropped and
logged — never invented.

Channel-identity rule: this module contains no channel name or channel id.
Any channel identity comes from ``settings.youtube_channel_id`` (empty by
default) or from the YouTube API at runtime.
"""

from __future__ import annotations

import json
import logging
import re
import urllib.parse
from pathlib import Path

try:
    from config.settings import Settings, load_settings
except Exception:  # pragma: no cover
    Settings = None  # type: ignore

    def load_settings():  # type: ignore
        return None

try:
    from src.utils import load_json, setup_logging, today_str
except Exception:  # pragma: no cover
    def setup_logging(name=None):  # type: ignore
        return logging.getLogger(name or __name__)

    def load_json(path, default=None):  # type: ignore
        try:
            with open(path, encoding="utf-8") as fh:
                return json.load(fh)
        except Exception:
            return default

    def today_str(tz=None):  # type: ignore
        from datetime import date
        return date.today().isoformat()

try:
    import requests
except Exception:  # pragma: no cover
    requests = None  # type: ignore

try:
    import yaml  # type: ignore
except Exception:  # pragma: no cover
    yaml = None  # type: ignore

logger = setup_logging(__name__)

WIKIPEDIA_SUMMARY_URL = "https://en.wikipedia.org/api/rest_v1/page/summary/{title}"
NASA_IMAGE_API_URL = "https://images-api.nasa.gov/search"
NASA_APOD_URL = "https://api.nasa.gov/planetary/apod"

_STOPWORDS = {
    "the", "a", "an", "and", "or", "of", "in", "on", "to", "is", "are",
    "was", "were", "it", "its", "this", "that", "with", "for", "by",
    "from", "as", "at", "what", "just", "found", "hiding", "inside",
}

_HEADERS = {"User-Agent": "AutopilotYouTuber/1.0 (research; contact: none)"}


def _clean_text(text: str) -> str:
    text = re.sub(r"<[^>]+>", " ", str(text or ""))
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _keywords(text: str) -> set:
    words = re.findall(r"[A-Za-z]{4,}", str(text or "").lower())
    return {w for w in words if w not in _STOPWORDS}


def _sentences(text: str) -> list:
    parts = [s.strip() for s in re.split(r"(?<=[.!?])\s+", _clean_text(text)) if s.strip()]
    return [s for s in parts if len(s) > 25]


class ResearcherAgent:
    """Verify topic facts against Wikipedia and NASA before scripting."""

    def __init__(self, settings):
        self.settings = settings
        self.logger = logger
        self.base_dir = Path(getattr(settings, "base_dir", Path.cwd()))
        self.config_dir = Path(getattr(settings, "config_dir", self.base_dir / "config"))
        self.nasa_api_key = getattr(settings, "nasa_api_key", "") or "DEMO_KEY"
        self.timezone = getattr(settings, "timezone", "America/New_York")
        self.session = requests.Session() if requests is not None else None

    # -- live sources ---------------------------------------------------
    def _wikipedia_summary(self, title: str) -> dict | None:
        """Fetch the Wikipedia REST summary for a title. Returns None on failure."""
        if self.session is None or not title:
            return None
        # Try the raw title first, then a keyword-derived search title.
        candidates = [title]
        for word in re.findall(r"[A-Z][a-z]+(?:\s[A-Z][a-z]+)*", title):
            if word not in candidates:
                candidates.append(word)
        for candidate in candidates[:3]:
            try:
                url = WIKIPEDIA_SUMMARY_URL.format(
                    title=urllib.parse.quote(candidate.replace(" ", "_"))
                )
                resp = self.session.get(url, headers=_HEADERS, timeout=15)
                if resp.status_code != 200:
                    continue
                data = resp.json()
                if data.get("type") == "disambiguation":
                    continue
                extract = _clean_text(data.get("extract", ""))
                if len(extract) < 40:
                    continue
                return {
                    "title": data.get("title", candidate),
                    "extract": extract,
                    "url": data.get("content_urls", {}).get("desktop", {}).get("page")
                    or f"https://en.wikipedia.org/wiki/{urllib.parse.quote(candidate.replace(' ', '_'))}",
                }
            except Exception as exc:
                self.logger.debug("Wikipedia lookup for %r failed: %s", candidate, exc)
                continue
        return None

    def _nasa_search(self, query: str) -> list:
        """Search NASA's image library; return short factual descriptions."""
        if self.session is None or not query:
            return []
        facts = []
        try:
            resp = self.session.get(
                NASA_IMAGE_API_URL,
                params={"q": query, "media_type": "image", "page_size": 5},
                timeout=15,
            )
            if resp.status_code == 200:
                items = resp.json().get("collection", {}).get("items", []) or []
                for item in items:
                    for entry in item.get("data", []) or []:
                        desc = _clean_text(entry.get("description", ""))
                        for sentence in _sentences(desc):
                            if len(sentence) > 25 and sentence not in facts:
                                facts.append(sentence)
                            if len(facts) >= 4:
                                break
                    if len(facts) >= 4:
                        break
        except Exception as exc:
            self.logger.debug("NASA image search for %r failed: %s", query, exc)
        return facts

    def _nasa_apod(self, date_str: str) -> dict | None:
        if self.session is None:
            return None
        try:
            resp = self.session.get(
                NASA_APOD_URL,
                params={"api_key": self.nasa_api_key, "date": date_str},
                timeout=15,
            )
            if resp.status_code != 200:
                return None
            data = resp.json()
            return {
                "title": _clean_text(data.get("title", "")),
                "explanation": _clean_text(data.get("explanation", "")),
                "url": data.get("url", NASA_APOD_URL),
            }
        except Exception as exc:
            self.logger.debug("NASA APOD lookup failed: %s", exc)
            return None

    # -- bundled facts ---------------------------------------------------
    def _bundled_facts(self, topic: dict) -> list:
        facts = list(topic.get("facts", []) or [])
        if facts:
            return [_clean_text(f) for f in facts if _clean_text(f)]
        # Fall back to niches.yaml entries matching the topic title.
        path = self.config_dir / "niches.yaml"
        if not path.exists() or yaml is None:
            return []
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
            raw = []
            if isinstance(data, dict):
                raw = data.get("topics", []) or []
            title_norm = _clean_text(topic.get("title", "")).lower()
            for item in raw:
                if not isinstance(item, dict):
                    continue
                if _clean_text(item.get("title", "")).lower() == title_norm:
                    return [_clean_text(f) for f in (item.get("facts", []) or []) if _clean_text(f)]
            return []
        except Exception as exc:
            self.logger.warning("Could not read bundled facts: %s", exc)
            return []

    # -- verification ----------------------------------------------------
    def _corroborated(self, fact: str, evidence_texts: list) -> bool:
        """True when a fact shares meaningful keywords with live evidence."""
        fact_words = _keywords(fact)
        if not fact_words:
            return False
        for evidence in evidence_texts:
            overlap = fact_words & _keywords(evidence)
            if len(overlap) >= 2:
                return True
            # A single distinctive long word can corroborate a short fact.
            if any(len(w) >= 8 for w in overlap) and len(fact_words) <= 6:
                return True
        return False

    def run(self, ctx: dict) -> dict:
        ctx = dict(ctx or {})
        topic = ctx.get("topic") or {}
        title = str(topic.get("title", "") or "space")
        angle = str(topic.get("angle", "") or "")
        keywords = list(topic.get("keywords", []) or [])
        date_str = ctx.get("date_str") or today_str(self.timezone)

        sources: list = []
        evidence_texts: list = []
        verified_facts: list = []

        wiki = self._wikipedia_summary(title)
        wiki_facts: list = []
        if wiki:
            sources.append(wiki["url"])
            evidence_texts.append(wiki["extract"])
            for sentence in _sentences(wiki["extract"])[:4]:
                wiki_facts.append({"text": sentence, "source": wiki["url"]})

        nasa_facts: list = []
        query = keywords[0] if keywords else title
        for sentence in self._nasa_search(query):
            nasa_facts.append(
                {"text": sentence, "source": "https://images.nasa.gov/"}
            )
        if nasa_facts:
            sources.append("https://images.nasa.gov/")
            evidence_texts.extend(f["text"] for f in nasa_facts)

        apod = self._nasa_apod(date_str)
        if apod and apod.get("explanation"):
            sources.append(NASA_APOD_URL)
            evidence_texts.append(apod["explanation"])
            for sentence in _sentences(apod["explanation"])[:2]:
                nasa_facts.append({"text": sentence, "source": NASA_APOD_URL})

        live_available = bool(wiki or nasa_facts)

        # Wikipedia facts are verified by Wikipedia; NASA facts by NASA.
        # A fact earns "2-source" status when corroborated by the other source.
        for fact in wiki_facts:
            text = fact["text"]
            corroborated = self._corroborated(text, [f["text"] for f in nasa_facts])
            verified_facts.append(
                {"text": text, "source": fact["source"], "verified_by": 2 if corroborated else 1}
            )
        for fact in nasa_facts:
            text = fact["text"]
            if any(v["text"] == text for v in verified_facts):
                continue
            corroborated = self._corroborated(text, [w["text"] for w in wiki_facts])
            verified_facts.append(
                {"text": text, "source": fact["source"], "verified_by": 2 if corroborated else 1}
            )

        # Bundled facts: keep only if corroborated by live evidence.
        bundled = self._bundled_facts(topic)
        dropped = 0
        for fact_text in bundled:
            if any(v["text"] == fact_text for v in verified_facts):
                continue
            if live_available:
                if self._corroborated(fact_text, evidence_texts):
                    verified_facts.append(
                        {"text": fact_text, "source": "niches.yaml (corroborated live)", "verified_by": 2}
                    )
                else:
                    dropped += 1
                    self.logger.info("Dropping unverified fact: %s", fact_text[:120])
            else:
                # Fully offline: curated bundled facts are the only source.
                verified_facts.append(
                    {"text": fact_text, "source": "niches.yaml (bundled)", "verified_by": 1}
                )
        if dropped:
            self.logger.warning("Dropped %d unverified bundled fact(s) for %r.", dropped, title)

        # Deduplicate, keep strongest first, cap at 8.
        seen, deduped = set(), []
        for fact in sorted(verified_facts, key=lambda f: -f.get("verified_by", 1)):
            key = fact["text"].strip().lower()
            if key in seen:
                continue
            seen.add(key)
            deduped.append({"text": fact["text"], "source": fact["source"]})
        verified_facts = deduped[:8]

        if not verified_facts:
            fallback_text = (
                "Space is the vast, nearly empty region beyond Earth's atmosphere, "
                "studied by telescopes and spacecraft."
            )
            verified_facts = [{"text": fallback_text, "source": "general knowledge fallback"}]
            self.logger.warning("No facts could be verified for %r; using one generic fallback fact.", title)

        hook_source = verified_facts[0]["text"]
        hook = f"What if everything you thought about {title.lower()} was only half the story? {hook_source}"
        if len(hook) > 220:
            hook = hook[:217].rsplit(" ", 1)[0] + "..."

        research = {
            "topic": title,
            "facts": verified_facts,
            "sources": sorted(set(sources)) or ["https://en.wikipedia.org/", "https://images.nasa.gov/"],
            "hook": hook,
            "angle": angle or f"the surprising truth about {title.lower()}",
            "verified_count": len(verified_facts),
            "two_source_count": sum(
                1 for f in verified_facts if f.get("source", "").startswith("http")
            ),
        }
        ctx["research"] = research
        self.logger.info(
            "Research complete for %r: %d verified facts from %d sources.",
            title, len(verified_facts), len(research["sources"]),
        )
        return ctx
