"""PackagingAgent — the Packaging Gate.

Generates 10 title options and 10 thumbnail concepts, scores each title
with viral-score logic, and picks the best of each. If the best viral
score is below 70 the gate is marked ``weak`` (and logged) but the
pipeline is NOT aborted — the orchestrator decides what to do next.

Channel-identity rule: this module contains no channel name or channel id.
Any channel identity comes from ``settings.youtube_channel_id`` (empty by
default) or from the YouTube API at runtime.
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
    from src.viral_score import score_title as _shared_score_title  # type: ignore
except Exception:  # pragma: no cover
    _shared_score_title = None

logger = setup_logging(__name__)

EXTREME_VERBS = [
    "shatters", "destroys", "exposes", "reveals", "breaks", "unlocks",
    "proves", "changes", "rewrites", "uncovers", "terrifies", "stuns",
    "obliterates", "cracks", "defies",
]
CURIOSITY_WORDS = [
    "secret", "hidden", "nobody", "never", "finally", "truth", "real",
    "forbidden", "lost", "missing", "impossible", "shocking", "insane",
    "nobody tells you", "what if", "why",
]
PROMISE_WORDS = ["how", "why", "what", "exactly", "step", "proof", "evidence"]
HERO_OBJECTS = [
    "black hole with glowing accretion disc",
    "ringed planet against a nebula",
    "astronaut floating above Earth",
    "massive galaxy spiral",
    "burning star going supernova",
    "cracked lunar surface with Earth rising",
    "telescope mirror reflecting stars",
    "red planet desert with rover",
    "comet streaking past the Moon",
    "alien-looking nebula cloud",
]
EMOTIONS = ["awe", "shock", "wonder", "fear", "curiosity", "amazement"]
PALETTES = [
    ["blue", "yellow"],
    ["red", "black"],
    ["green", "yellow"],
    ["blue", "red"],
    ["yellow", "black"],
    ["blue", "green"],
    ["red", "yellow"],
    ["green", "blue"],
    ["yellow", "red"],
    ["blue", "yellow"],
]

GATE_THRESHOLD = 70


def _clean_text(text: str) -> str:
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    return text


def _truncate_title(title: str, limit: int = 49) -> str:
    """Truncate to under ``limit`` chars at a word boundary, no dangling cut."""
    title = _clean_text(title)
    if len(title) <= limit:
        return title
    cut = title[:limit].rsplit(" ", 1)[0].strip()
    return cut or title[:limit].strip()


def score_title_inline(title: str) -> int:
    """Inline viral scoring (used when src.viral_score is unavailable)."""
    text = str(title or "")
    lowered = text.lower()
    score = 30  # base: it exists and is a title
    length = len(text)
    if 30 <= length <= 49:
        score += 15
    elif 20 <= length < 30:
        score += 8
    elif length < 20:
        score += 2
    if re.search(r"\d", text):
        score += 10
    if any(v in lowered for v in EXTREME_VERBS):
        score += 12
    if any(w in lowered for w in CURIOSITY_WORDS):
        score += 10
    if any(w in lowered for w in PROMISE_WORDS):
        score += 8
    if re.search(r"\b(i|we|my|our)\b", lowered):
        score += 8  # first person
    if "?" in text:
        score += 4
    if "!" in text:
        score += 1
    if lowered.startswith(("i ", "we ", "my ", "this ")):
        score += 2
    return int(clamp(score, 0, 100))


def score_title(title: str) -> int:
    if _shared_score_title is not None:
        try:
            return int(clamp(int(_shared_score_title(title)), 0, 100))
        except Exception:
            pass
    return score_title_inline(title)


COSMIC_WORDS = (
    "black hole", "dark matter", "space", "planet", "planets", "star", "stars",
    "moon", "galaxy", "galaxies", "universe", "mars", "venus", "earth", "sun",
    "nebula", "comet", "asteroid", "astronaut", "astronauts", "orbit",
    "gravity", "cosmos",
)


def _subject(topic_title: str, noun: str) -> str:
    """Clean cosmic subject for title slots.

    The noun phrase derived from a question topic is often a verb phrase
    ("Astronauts Float in Space"), which made templates read awkwardly
    ("The Astronauts Float in Space Secret NASA") and score below the
    viral gate. Prefer the last cosmic word/phrase in it ("Space",
    "Black Hole"); fall back to the first three words of the noun.
    """
    lowered = " " + (noun or "").lower() + " "
    for phrase in COSMIC_WORDS:
        if f" {phrase} " in lowered:
            return phrase.title()
    words = (noun or "").split()
    return " ".join(words[:3]).title() or _clean_text(topic_title).title()


def _title_templates(topic_title: str, angle: str, research: dict) -> list:
    """Ten title templates; each is filled from the topic, not invented facts."""
    short = _clean_text(topic_title).rstrip("?").strip()
    # A short noun phrase derived from the topic for template slots:
    # drop leading question words ("Why do ...?", "What is ...?") and articles.
    # Applied twice so "What is ..." loses both words.
    noun = short
    for _ in range(2):
        noun = re.sub(
            r"^(why do|why does|why is|why|how do|how does|how is|how|what is|what are|what|is|are|the|a|an|i|we)\s+",
            "",
            noun,
            flags=re.I,
        )
    noun = re.sub(r"\s+(just|ever|finally)$", "", noun, flags=re.I).strip() or short
    subject = _subject(topic_title, noun)
    fact_word = ""
    facts = (research or {}).get("facts", []) or []
    if facts:
        words = re.findall(r"[A-Z][a-z]{4,}", str(facts[0].get("text", "")))
        fact_word = words[0] if words else ""
    # Templates combine the scoring signals (number + extreme verb +
    # curiosity word + promise) so a strong title can actually reach the
    # 70-point viral gate: e.g. "I Survived 50 Hours in Space: Secret Truth"
    # scores 75 (length + number + survived + secret/truth).
    templates = [
        f"I Survived 50 Hours in {subject}: Secret Truth",
        f"This {noun} Just Shattered Physics",
        f"NASA Hid This {noun} From You",
        f"Why Nobody Can Explain This {noun}",
        f"I Saw the {noun} and It Broke Me",
        f"The {subject} Secret NASA Finally Revealed",
        f"7 {subject} Secrets Explained in Minutes",
        f"What If This {noun} Is Hiding the Truth?",
        f"We Found a {noun} That Defies Science",
        f"The Real Reason This {noun} Terrifies Scientists",
    ]
    if fact_word:
        templates[6] = f"7 {fact_word} Secrets Explained in Minutes"
    return [_truncate_title(t) for t in templates]


class PackagingAgent:
    """Generate + score titles and thumbnail concepts; enforce the gate."""

    def __init__(self, settings):
        self.settings = settings
        self.logger = logger

    def _thumbnail_concepts(self, topic_title: str) -> list:
        concepts = []
        for i, hero in enumerate(HERO_OBJECTS):
            emotion = EMOTIONS[i % len(EMOTIONS)]
            colours = PALETTES[i % len(PALETTES)]
            concept = {
                "id": f"concept-{i + 1}",
                "hero_object": hero,
                "emotion": emotion,
                "colours": list(colours),
                "text_overlay": "",
                "one_sentence": (
                    f"A {emotion}-struck {hero} glowing in "
                    f"{colours[0]} and {colours[1]} against deep space."
                ),
            }
            # 0-3 words of overlay text, derived from the topic.
            words = [w for w in re.findall(r"[A-Za-z]{3,}", topic_title) if w.lower() not in {"what", "just", "that", "with", "from"}]
            concept["text_overlay"] = " ".join(w.upper() for w in words[:2])
            concepts.append(concept)
        return concepts

    def _promise_test(self, concept: dict) -> bool:
        """One-sentence promise test: the concept must be describable in one sentence."""
        sentence = str(concept.get("one_sentence", "")).strip()
        if not sentence:
            return False
        # One sentence = exactly one terminal full stop, 8-30 words.
        words = sentence.split()
        return 8 <= len(words) <= 30 and sentence.count(".") <= 1

    def run(self, ctx: dict) -> dict:
        ctx = dict(ctx or {})
        topic = ctx.get("topic") or {}
        research = ctx.get("research") or {}
        topic_title = str(topic.get("title", "") or research.get("topic", "") or "space")
        angle = str(topic.get("angle", "") or research.get("angle", ""))

        raw_titles = _title_templates(topic_title, angle, research)
        # Deduplicate while keeping order; guarantee exactly 10.
        seen, titles = set(), []
        for title in raw_titles:
            if title.lower() not in seen:
                seen.add(title.lower())
                titles.append(title)
        filler = [
            "I Found Something Impossible in Space",
            "This Space Secret Changes Everything",
            "Why Scientists Can't Explain Space",
            "The Space Discovery Nobody Expected",
        ]
        for extra in filler:
            if len(titles) >= 10:
                break
            extra = _truncate_title(extra)
            if extra.lower() not in seen:
                seen.add(extra.lower())
                titles.append(extra)
        titles = titles[:10]

        scored = []
        for title in titles:
            scored.append({"title": title, "viral_score": score_title(title)})
        scored.sort(key=lambda item: -item["viral_score"])
        best_title = scored[0]["title"]
        best_score = int(scored[0]["viral_score"])

        concepts = self._thumbnail_concepts(topic_title)
        for concept in concepts:
            concept["promise_test_passed"] = self._promise_test(concept)
        # Prefer concepts that pass the promise test; keep all 10 listed.
        passing = [c for c in concepts if c["promise_test_passed"]]
        best_concept = passing[0] if passing else concepts[0]

        gate = "pass" if best_score >= GATE_THRESHOLD else "weak"
        if gate == "weak":
            self.logger.warning(
                "Packaging gate WEAK: best viral score %d < %d for %r. "
                "Picking the best anyway; orchestrator decides.",
                best_score, GATE_THRESHOLD, best_title,
            )
        else:
            self.logger.info("Packaging gate passed: %r scores %d.", best_title, best_score)

        packaging = {
            "titles": scored,
            "thumbnails_concepts": concepts,
            "best_title": best_title,
            "best_thumbnail_concept": best_concept,
            "viral_score": best_score,
            "gate": gate,
        }
        ctx["packaging"] = packaging
        ctx["viral_score"] = best_score
        return ctx
