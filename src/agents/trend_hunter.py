"""TrendHunterAgent — picks today's trending space topic.

Sources, in order: pytrends rising queries, YouTube search (best effort),
NASA APOD, then rotation from config/niches.yaml. Never repeats a topic
already recorded in data/state.json ``done_topics``.

Channel-identity rule: this module contains no channel name or channel id.
Any channel identity comes from ``settings.youtube_channel_id`` (empty by
default) or from the YouTube API at runtime.
"""

from __future__ import annotations

import json
import logging
import random
import re
from datetime import date
from pathlib import Path

try:
    from config.settings import Settings, load_settings
except Exception:  # pragma: no cover - contracts may load later
    Settings = None  # type: ignore

    def load_settings():  # type: ignore
        return None

try:
    from src.utils import (
        clamp,
        ensure_dir,
        load_json,
        now_in_timezone,
        safe_filename,
        setup_logging,
        today_str,
    )
except Exception:  # pragma: no cover
    def setup_logging(name=None):  # type: ignore
        return logging.getLogger(name or __name__)

    def load_json(path, default=None):  # type: ignore
        try:
            with open(path, encoding="utf-8") as fh:
                return json.load(fh)
        except Exception:
            return default

    def ensure_dir(path):  # type: ignore
        Path(path).mkdir(parents=True, exist_ok=True)
        return Path(path)

    def safe_filename(text, max_len=80):  # type: ignore
        text = re.sub(r"[^A-Za-z0-9\-_ ]+", "", str(text)).strip().replace(" ", "-")
        return text[:max_len] or "untitled"

    def today_str(tz=None):  # type: ignore
        return date.today().isoformat()

    def now_in_timezone(tz=None):  # type: ignore
        from datetime import datetime
        return datetime.now()

    def clamp(value, lo, hi):  # type: ignore
        return max(lo, min(hi, value))

try:
    import requests
except Exception:  # pragma: no cover
    requests = None  # type: ignore

try:
    from pytrends.request import TrendReq  # type: ignore
except Exception:  # pragma: no cover
    TrendReq = None  # type: ignore

try:
    import yaml  # type: ignore
except Exception:  # pragma: no cover
    yaml = None  # type: ignore

logger = setup_logging(__name__)

# Generic fallback pool. These are topic ideas, not channel branding.
FALLBACK_TOPICS = [
    {
        "title": "What NASA Just Found Hiding Inside a Black Hole",
        "angle": "new black hole discovery explained simply",
        "keywords": ["black hole", "NASA", "space discovery"],
        "facts": [
            "A black hole is a region of space where gravity is so strong that nothing, not even light, can escape.",
            "The edge of a black hole is called the event horizon.",
            "NASA studies black holes with space telescopes that detect X-rays from hot gas falling in.",
        ],
        "series": "space",
    },
    {
        "title": "I Found the One Planet That Should Not Exist",
        "angle": "an exoplanet that breaks the rules of planet formation",
        "keywords": ["exoplanet", "planet", "space"],
        "facts": [
            "An exoplanet is a planet that orbits a star outside our solar system.",
            "Thousands of exoplanets have been confirmed by space telescopes.",
            "Some exoplanets orbit so close to their stars that a year lasts only a few days.",
        ],
        "series": "space",
    },
    {
        "title": "The Moon Is Hiding Something Massive Under Its Surface",
        "angle": "a hidden mass beneath the Moon and what it means",
        "keywords": ["Moon", "NASA", "lunar"],
        "facts": [
            "The Moon is Earth's only natural satellite.",
            "Large underground masses on the Moon can slightly change the pull of gravity above them.",
            "NASA's GRAIL mission mapped the Moon's gravity in detail.",
        ],
        "series": "space",
    },
    {
        "title": "James Webb Just Saw the Farthest Galaxy Ever Found",
        "angle": "the most distant galaxy seen so far and the early universe",
        "keywords": ["James Webb", "galaxy", "telescope"],
        "facts": [
            "The James Webb Space Telescope observes infrared light from the early universe.",
            "Light from very distant galaxies has travelled for billions of years to reach us.",
            "Studying distant galaxies helps scientists learn how the first stars formed.",
        ],
        "series": "space",
    },
    {
        "title": "Mars Has Water Hiding Where Nobody Looked",
        "angle": "hidden water on Mars and the search for life",
        "keywords": ["Mars", "water", "NASA"],
        "facts": [
            "Mars once had liquid water flowing on its surface long ago.",
            "Water ice exists today at the Martian poles and below the surface.",
            "NASA rovers search Mars for signs of past microbial life.",
        ],
        "series": "space",
    },
    {
        "title": "A Star Exploded and Scientists Caught It Live",
        "angle": "a supernova caught in real time",
        "keywords": ["supernova", "star", "explosion"],
        "facts": [
            "A supernova is the powerful explosion of a star at the end of its life.",
            "A supernova can briefly outshine an entire galaxy.",
            "The elements made in supernovae include the building blocks of planets and people.",
        ],
        "series": "space",
    },
    {
        "title": "The Sun Just Did Something It Was Not Supposed to Do",
        "angle": "unexpected solar activity and its effect on Earth",
        "keywords": ["Sun", "solar storm", "space weather"],
        "facts": [
            "The Sun follows an activity cycle of about eleven years.",
            "Solar flares can disrupt radio signals and power grids on Earth.",
            "NASA's Parker Solar Probe flies closer to the Sun than any spacecraft before it.",
        ],
        "series": "space",
    },
    {
        "title": "We Found a Second Earth and It Changes Everything",
        "angle": "an Earth-like planet in the habitable zone",
        "keywords": ["Earth-like planet", "habitable zone", "exoplanet"],
        "facts": [
            "The habitable zone is the region around a star where liquid water could exist on a planet's surface.",
            "Earth-sized planets have been found orbiting in the habitable zones of other stars.",
            "Telescopes study exoplanet atmospheres for water vapour and other gases.",
        ],
        "series": "space",
    },
]

TREND_QUERIES = ["space", "NASA", "black hole", "James Webb", "Mars", "Moon"]


def _slug(text: str) -> str:
    return safe_filename(str(text).lower(), max_len=80)


def _clean_text(text: str) -> str:
    text = re.sub(r"<[^>]+>", " ", str(text or ""))
    text = re.sub(r"\s+", " ", text).strip()
    return text


class TrendHunterAgent:
    """Pick today's trending space topic without repeating past topics."""

    def __init__(self, settings):
        self.settings = settings
        self.logger = logger
        self.base_dir = Path(getattr(settings, "base_dir", Path.cwd()))
        self.data_dir = Path(getattr(settings, "data_dir", self.base_dir / "data"))
        self.config_dir = Path(getattr(settings, "config_dir", self.base_dir / "config"))
        self.nasa_api_key = getattr(settings, "nasa_api_key", "") or "DEMO_KEY"
        self.timezone = getattr(settings, "timezone", "America/New_York")
        self.niche = getattr(settings, "niche", "space") or "space"

    # -- state ---------------------------------------------------------
    def _load_state(self) -> dict:
        state = load_json(self.data_dir / "state.json", default={}) or {}
        if not isinstance(state, dict):
            return {}
        return state

    def _done_slugs(self) -> set:
        state = self._load_state()
        done = state.get("done_topics", []) or []
        slugs = set()
        for item in done:
            if isinstance(item, dict):
                slugs.add(_slug(item.get("title", "")))
                slugs.add(_slug(item.get("slug", "")))
            else:
                slugs.add(_slug(item))
        return {s for s in slugs if s}

    # -- niches.yaml ----------------------------------------------------
    def _topics_from_niches(self) -> list:
        path = self.config_dir / "niches.yaml"
        if not path.exists():
            return []
        try:
            if yaml is not None:
                data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
                topics = []
                if isinstance(data, dict):
                    raw = data.get("topics") or data.get(self.niche) or []
                    if isinstance(raw, dict):
                        raw = raw.get("topics", []) or []
                    for item in raw or []:
                        if isinstance(item, dict) and item.get("title"):
                            topics.append(
                                {
                                    "title": str(item["title"]),
                                    "angle": str(item.get("angle", "")),
                                    "keywords": list(item.get("keywords", []) or []),
                                    "facts": list(item.get("facts", []) or []),
                                    "series": str(item.get("series", self.niche)),
                                }
                            )
                return topics
            # No yaml library: crude title extraction, never fatal.
            titles = re.findall(r"title:\s*[\"']?([^\"'\n]+)", path.read_text(encoding="utf-8"))
            return [{"title": t.strip(), "angle": "", "keywords": [], "facts": [], "series": self.niche} for t in titles]
        except Exception as exc:
            self.logger.warning("Could not read niches.yaml: %s", exc)
            return []

    # -- live sources ---------------------------------------------------
    def _pytrends_topics(self) -> list:
        if TrendReq is None:
            return []
        try:
            pytrends = TrendReq(hl="en-US", tz=360, timeout=(10, 25))
            found = []
            for query in TREND_QUERIES[:3]:
                try:
                    pytrends.build_payload([query], timeframe="now 7-d")
                    rising = pytrends.related_queries().get(query, {}).get("rising")
                    if rising is not None:
                        for _, row in rising.head(3).iterrows():
                            term = str(row.get("query", "")).strip()
                            if len(term) >= 4:
                                found.append(
                                    {
                                        "title": term.title(),
                                        "angle": f"why {term} is trending in space news right now",
                                        "keywords": [term, query, "space"],
                                        "facts": [],
                                        "series": self.niche,
                                    }
                                )
                except Exception as exc:
                    self.logger.debug("pytrends query %r failed: %s", query, exc)
                    continue
            return found
        except Exception as exc:
            self.logger.warning("pytrends unavailable: %s", exc)
            return []

    def _youtube_search_topics(self) -> list:
        if requests is None:
            return []
        try:
            resp = requests.get(
                "https://www.youtube.com/results",
                params={"search_query": "NASA space discovery"},
                headers={"User-Agent": "Mozilla/5.0"},
                timeout=15,
            )
            if resp.status_code != 200:
                return []
            titles = re.findall(r'"title":\{"simpleText":"([^"]+)"\}', resp.text)
            seen, found = set(), []
            for title in titles:
                clean = _clean_text(title)
                if len(clean) < 15 or len(clean) > 90 or clean.lower() in seen:
                    continue
                seen.add(clean.lower())
                found.append(
                    {
                        "title": clean,
                        "angle": "what viewers are searching for about space right now",
                        "keywords": ["space", "NASA"],
                        "facts": [],
                        "series": self.niche,
                    }
                )
                if len(found) >= 3:
                    break
            return found
        except Exception as exc:
            self.logger.debug("YouTube search lookup failed: %s", exc)
            return []

    def _nasa_apod_topic(self) -> list:
        if requests is None:
            return []
        try:
            resp = requests.get(
                "https://api.nasa.gov/planetary/apod",
                params={"api_key": self.nasa_api_key, "date": today_str(self.timezone)},
                timeout=15,
            )
            if resp.status_code != 200:
                return []
            data = resp.json()
            title = _clean_text(data.get("title", ""))
            explanation = _clean_text(data.get("explanation", ""))
            if not title:
                return []
            facts = []
            if explanation:
                sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", explanation) if len(s.strip()) > 20]
                facts = sentences[:3]
            return [
                {
                    "title": title,
                    "angle": "NASA's astronomy picture of the day, explained simply",
                    "keywords": ["NASA", "APOD", "space"],
                    "facts": facts,
                    "series": self.niche,
                }
            ]
        except Exception as exc:
            self.logger.debug("NASA APOD lookup failed: %s", exc)
            return []

    # -- selection ------------------------------------------------------
    def _score(self, topic: dict, source: str) -> int:
        score = 50
        if source == "pytrends":
            score += 25
        elif source == "youtube_search":
            score += 20
        elif source == "nasa_apod":
            score += 15
        elif source == "niches":
            score += 10
        title = topic.get("title", "")
        if any(ch.isdigit() for ch in title):
            score += 5
        if len(topic.get("facts", [])) >= 3:
            score += 5
        if len(topic.get("keywords", [])) >= 2:
            score += 5
        return int(clamp(score, 0, 100))

    def run(self, ctx: dict) -> dict:
        ctx = dict(ctx or {})
        date_str = ctx.get("date_str") or today_str(self.timezone)
        ctx["date_str"] = date_str
        done = self._done_slugs()

        candidates = []  # (topic, source)
        for topic in self._pytrends_topics():
            candidates.append((topic, "pytrends"))
        for topic in self._youtube_search_topics():
            candidates.append((topic, "youtube_search"))
        for topic in self._nasa_apod_topic():
            candidates.append((topic, "nasa_apod"))
        for topic in self._topics_from_niches():
            candidates.append((topic, "niches"))
        for topic in FALLBACK_TOPICS:
            candidates.append((dict(topic), "fallback"))

        # Deterministic rotation seeded by the date so reruns agree.
        rng = random.Random(date_str)
        rng.shuffle(candidates)

        chosen, source = None, "fallback"
        for topic, src in candidates:
            if _slug(topic.get("title", "")) not in done and topic.get("title"):
                chosen, source = topic, src
                break
        if chosen is None:
            # Every candidate is used up: vary the angle of the first
            # fallback topic so the video is genuinely different.
            chosen = dict(FALLBACK_TOPICS[0])
            chosen["angle"] = (
                chosen.get("angle", "") + f" — fresh angle for {date_str}"
            )
            source = "fallback_variation"
            self.logger.warning("All known topics are done; using a fresh angle variation.")

        score = self._score(chosen, source)
        trend = {
            "source": source,
            "keywords": list(chosen.get("keywords", []) or [self.niche]),
            "score": score,
            "date_str": date_str,
        }
        ctx["trend"] = trend
        if not ctx.get("topic"):
            ctx["topic"] = {
                "title": chosen["title"],
                "angle": chosen.get("angle", ""),
                "keywords": trend["keywords"],
                "facts": list(chosen.get("facts", []) or []),
                "series": chosen.get("series", self.niche),
                "slug": _slug(chosen["title"]),
            }
            self.logger.info("Trend picked from %s (score %d): %s", source, score, chosen["title"])
        else:
            self.logger.info("Topic already set; trend recorded from %s (score %d).", source, score)
        return ctx
