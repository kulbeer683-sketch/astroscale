"""ScriptwriterAgent — minute-mapped script for a retention-first video.

Structure:
  0-5s    first sentence = best title verbatim; first shot = thumbnail concept
  0-1min  promise + stakes + curiosity anchor (one question, answered only at payoff)
  1-3min  escalation staircase
  ~3min   re-hook spectacle
  3-6min  best simple facts
  ~6min   second re-hook
  back half deeper explanation
  last 30s payoff, then a hard cut. NO outro.

Visual change every 3-5s, encoded as scenes. Hooks rotate through 20
templates by day-of-year. AI (Gemini, then Groq, then OpenAI) is tried
first when a key exists; otherwise the script is built deterministically
from verified research facts — always a complete 1200-1500 word script.

Channel-identity rule: this module contains no channel name or channel id.
Any channel identity comes from ``settings.youtube_channel_id`` (empty by
default) or from the YouTube API at runtime.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import date

try:
    from config.settings import Settings, load_settings
except Exception:  # pragma: no cover
    Settings = None  # type: ignore

    def load_settings():  # type: ignore
        return None

try:
    from src.utils import clamp, setup_logging, today_str
except Exception:  # pragma: no cover
    def setup_logging(name=None):  # type: ignore
        return logging.getLogger(name or __name__)

    def today_str(tz=None):  # type: ignore
        return date.today().isoformat()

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

WORDS_PER_MIN = 130
MIN_WORDS = 1200
MAX_WORDS = 1500

# 20 hook templates, rotated by day-of-year. {topic} is the video title/topic.
HOOK_TEMPLATES = [
    "{title}. And I can prove it in the next nine minutes.",
    "Stop scrolling. {title} — and the proof is weirder than the claim.",
    "Nobody told you this about {topic}. Until now.",
    "{title}. Here is the one piece of evidence that changes everything.",
    "I did not believe it either. Then I saw the data behind {topic}.",
    "What if {topic} is not what you think it is? Stay for the payoff.",
    "{title}. The answer is at the end — and it is not what you expect.",
    "Scientists tried to hide this. {title}.",
    "One question: {question} The answer will shock you.",
    "{title}. I am going to show you exactly why it matters.",
    "You have heard the headlines. You have not heard this about {topic}.",
    "{title}. And it all starts with one impossible fact.",
    "Forget everything you know about {topic}. Here is the real story.",
    "{title}. The twist at the end reframes the whole thing.",
    "This is the most important thing happening in space right now: {topic}.",
    "{title}. Watch until the end — the last thirty seconds change it all.",
    "I went looking for a simple answer about {topic}. I found a mystery.",
    "{title}. Three facts. One payoff. Zero fluff.",
    "If you only watch one space video today, make it this one: {title}.",
    "{title}. And yes — the evidence is real, and I will show it to you.",
]

ELABORATIONS = [
    "Here is what that actually means in plain language.",
    "Think about that for a second, because the scale is hard to hold in your head.",
    "That is not a guess. That is what the measurements say.",
    "And this is where the story gets stranger.",
    "Keep that number in mind. It matters again at the payoff.",
    "Most people stop here. We are going deeper.",
    "That one fact alone rewrites how you picture the universe.",
    "Now, here is the part nobody talks about.",
    "Let me say that again, slower, because it deserves it.",
    "If that sounds impossible, good. It should.",
]

VISUALS = [
    "slow push-in on a glowing nebula",
    "starfield drifting past the camera",
    "close-up of a ringed planet",
    "telescope mirror catching starlight",
    "animated scale comparison against Earth",
    "black hole accretion disc swirling",
    "astronaut silhouette against the Sun",
    "data visualisation sweeping across the frame",
    "lunar surface with Earth rising",
    "galaxy spiral rotating slowly",
]

EMOTIONS = ["awe", "curiosity", "tension", "wonder", "shock", "awe", "curiosity", "tension"]


def _clean_text(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def _word_count(text: str) -> int:
    return len(re.findall(r"[A-Za-z0-9']+", str(text or "")))


def _sentences(text: str) -> list:
    parts = [s.strip() for s in re.split(r"(?<=[.!?])\s+", _clean_text(text)) if s.strip()]
    return parts


def _fmt_time(seconds: int) -> str:
    minutes, secs = divmod(int(seconds), 60)
    return f"{minutes}:{secs:02d}"


class ScriptwriterAgent:
    """Build the full minute-mapped script, with scenes and chapters."""

    def __init__(self, settings):
        self.settings = settings
        self.logger = logger
        self.length_min = int(getattr(settings, "video_length_min", 9) or 9)
        self.timezone = getattr(settings, "timezone", "America/New_York")
        self.gemini_api_key = getattr(settings, "gemini_api_key", "") or ""
        self.groq_api_key = getattr(settings, "groq_api_key", "") or ""
        self.openai_api_key = getattr(settings, "openai_api_key", "") or ""
        self.openai_model = getattr(settings, "openai_model", "") or "gpt-4o-mini"

    # -- AI backends ------------------------------------------------------
    def _ai_text(self, prompt: str) -> str:
        """Try Gemini, then Groq, then OpenAI. Return '' when unavailable."""
        if self.gemini_api_key and genai is not None:
            try:
                genai.configure(api_key=self.gemini_api_key)
                model = genai.GenerativeModel("gemini-1.5-flash")
                resp = model.generate_content(prompt)
                text = _clean_text(getattr(resp, "text", "") or "")
                if _word_count(text) >= 800:
                    return text
            except Exception as exc:
                self.logger.warning("Gemini script generation failed: %s", exc)
        if self.groq_api_key and Groq is not None:
            try:
                client = Groq(api_key=self.groq_api_key)
                resp = client.chat.completions.create(
                    model="llama-3.3-70b-versatile",
                    messages=[{"role": "user", "content": prompt}],
                    temperature=0.7,
                    max_tokens=4000,
                )
                text = _clean_text(resp.choices[0].message.content or "")
                if _word_count(text) >= 800:
                    return text
            except Exception as exc:
                self.logger.warning("Groq script generation failed: %s", exc)
        if self.openai_api_key and OpenAI is not None:
            try:
                client = OpenAI(api_key=self.openai_api_key)
                resp = client.chat.completions.create(
                    model=self.openai_model,
                    messages=[{"role": "user", "content": prompt}],
                    temperature=0.7,
                    max_tokens=4000,
                )
                text = _clean_text(resp.choices[0].message.content or "")
                if _word_count(text) >= 800:
                    return text
            except Exception as exc:
                self.logger.warning("OpenAI script generation failed: %s", exc)
        return ""

    # -- deterministic builder --------------------------------------------
    def _deterministic_script(self, title: str, hook: str, question: str,
                              facts: list, target_words: int) -> str:
        """Assemble a complete script from verified facts only."""
        fact_texts = [f.get("text", "") for f in facts if f.get("text")]
        if not fact_texts:
            fact_texts = [
                "Space is the vast, nearly empty region beyond Earth's atmosphere, studied by telescopes and spacecraft."
            ]

        def fact(i: int) -> str:
            return fact_texts[i % len(fact_texts)]

        sections = []
        # 0-1 min: promise + stakes + curiosity anchor.
        sections.append(
            f"{title}. {hook} Here is my promise: by the end of this video you will "
            f"understand exactly what is going on, and why it matters to you. The stakes are "
            f"real, because this changes how we see our place in the universe. And here is the "
            f"question I want you to hold onto: {question} Do not skip ahead. The answer only "
            f"makes sense once you have seen the evidence, and the evidence is coming. "
            f"{fact(0)} {ELABORATIONS[0]}"
        )
        # 1-3 min: escalation staircase.
        sections.append(
            f"Let us climb this step by step. First, the basics. {fact(1)} {ELABORATIONS[1]} "
            f"Now the next step up. {fact(2)} {ELABORATIONS[2]} And the next. {fact(0)} "
            f"{ELABORATIONS[3]} Notice how each step makes the picture bigger, not smaller. "
            f"That is the staircase. Every fact raises the stakes, and the top of the staircase "
            f"is a view you have not seen yet. {fact(3) if len(fact_texts) > 3 else fact(1)}"
        )
        # ~3 min: re-hook spectacle.
        sections.append(
            f"Stop. Look at this. {fact(2)} Imagine standing there, watching it happen in real "
            f"time. {ELABORATIONS[4]} This is the spectacle moment, the one you will remember "
            f"tomorrow. {fact(1)} {ELABORATIONS[5]} If you were going to share one moment from "
            f"this video, it would be this one. But do not leave yet, because the best facts "
            f"are still ahead."
        )
        # 3-6 min: best simple facts.
        sections.append(
            f"Here are the facts, plain and simple. {fact(0)} {ELABORATIONS[6]} {fact(1)} "
            f"{ELABORATIONS[7]} {fact(2)} {ELABORATIONS[8]} {fact(3) if len(fact_texts) > 3 else fact(0)} "
            f"{ELABORATIONS[9]} Each of these is simple on its own. Together, they point at "
            f"something much bigger. Keep the question in mind: {question}"
        )
        # ~6 min: second re-hook.
        sections.append(
            f"Just when you think you have the full picture, here is the twist. {fact(1)} "
            f"{ELABORATIONS[3]} Everything you heard so far was the setup. What comes next is "
            f"the explanation that ties it together. {fact(2)} {ELABORATIONS[0]} Stay with me. "
            f"We are in the back half now, and this is where it pays off."
        )
        # Back half: deeper explanation.
        sections.append(
            f"So let us go deeper. {fact(0)} What does that mean for how the universe works? "
            f"It means the simple story was never the whole story. {fact(3) if len(fact_texts) > 3 else fact(2)} "
            f"{ELABORATIONS[1]} Scientists do not agree on every detail, and that disagreement is "
            f"a good thing. It means the question is alive. {fact(1)} {ELABORATIONS[2]} And now "
            f"you have the pieces. You have the facts, the scale, and the stakes. There is only "
            f"one thing left: the answer to the question we started with."
        )
        # Last 30s: payoff, then hard cut.
        sections.append(
            f"Here is the answer. {question} The answer is this: {fact(0)} That is the payoff. "
            f"{fact(2)} Everything in this video was building to that one idea. Hold onto it."
        )

        text = " ".join(sections)
        # Expand deterministically until the target word count is reached,
        # cycling facts with fresh elaboration framing (no invented facts).
        idx = 0
        guard = 0
        while _word_count(text) < target_words and guard < 60:
            guard += 1
            i = idx % len(fact_texts)
            elaboration = ELABORATIONS[(idx + 3) % len(ELABORATIONS)]
            insert = f" {fact_texts[i]} {elaboration}"
            # Insert before the payoff paragraph so the payoff stays last.
            marker = "Here is the answer."
            pos = text.rfind(marker)
            if pos > 0:
                text = text[:pos] + insert.strip() + " " + text[pos:]
            else:
                text += insert
            idx += 1
        # Trim to the max without cutting mid-sentence where possible.
        words = text.split()
        if len(words) > MAX_WORDS:
            trimmed = " ".join(words[:MAX_WORDS])
            last_stop = max(trimmed.rfind("."), trimmed.rfind("!"), trimmed.rfind("?"))
            if last_stop > len(trimmed) * 0.7:
                trimmed = trimmed[: last_stop + 1]
            # Re-append the payoff so the ending is never lost.
            payoff = " Here is the answer. " + fact_texts[0] + " That is the payoff."
            text = trimmed + payoff
        return text

    # -- scenes / chapters --------------------------------------------------
    def _build_scenes(self, full_text: str, duration_sec: int,
                      first_visual: str) -> list:
        sentences = _sentences(full_text)
        if not sentences:
            sentences = [full_text]
        # ~4 seconds per scene at ~130 wpm -> ~9 words per scene.
        scenes = []
        current_words: list = []
        start = 0.0
        scene_idx = 0

        def flush(end_sec: float):
            nonlocal scene_idx, current_words
            if not current_words:
                return
            narration = " ".join(current_words)
            word_count = _word_count(narration)
            span = max(3.0, min(5.0, word_count / (WORDS_PER_MIN / 60.0)))
            end = min(float(duration_sec), start + span) if end_sec is None else float(end_sec)
            emotion = EMOTIONS[scene_idx % len(EMOTIONS)]
            visual = first_visual if scene_idx == 0 else VISUALS[scene_idx % len(VISUALS)]
            scenes.append(
                {
                    "start_sec": round(start, 2),
                    "end_sec": round(end, 2),
                    "narration": narration,
                    "visual": visual,
                    "on_screen_text": narration[:40].strip(),
                    "emotion": emotion,
                }
            )
            scene_idx += 1
            current_words = []

        for sentence in sentences:
            words = sentence.split()
            if _word_count(" ".join(current_words + words)) > 12 and current_words:
                # Estimate this scene's end from word count.
                span = max(3.0, min(5.0, _word_count(" ".join(current_words)) / (WORDS_PER_MIN / 60.0)))
                end = min(float(duration_sec), start + span)
                flush(end)
                start = end
            current_words.extend(words)
        if current_words:
            flush(float(duration_sec))
        # Fix overlaps/gaps: make scenes contiguous.
        for i, scene in enumerate(scenes):
            if i == 0:
                scene["start_sec"] = 0.0
            else:
                scene["start_sec"] = scenes[i - 1]["end_sec"]
            if i == len(scenes) - 1:
                scene["end_sec"] = float(duration_sec)
            scene["start_sec"] = round(float(scene["start_sec"]), 2)
            scene["end_sec"] = round(float(scene["end_sec"]), 2)
        return scenes

    def _build_chapters(self, duration_sec: int, question: str) -> list:
        marks = [
            (0, "The promise"),
            (60, "The staircase begins"),
            (180, "The spectacle"),
            (240, "The simple facts"),
            (360, "The twist"),
            (420, "Going deeper"),
            (max(0, duration_sec - 30), "The payoff"),
        ]
        chapters = []
        for seconds, label in marks:
            if seconds < duration_sec:
                chapters.append({"time": _fmt_time(seconds), "label": label, "seconds": int(seconds)})
        # Curiosity labels only — never a spoiler of the payoff.
        return chapters

    def run(self, ctx: dict) -> dict:
        ctx = dict(ctx or {})
        topic = ctx.get("topic") or {}
        research = ctx.get("research") or {}
        packaging = ctx.get("packaging") or {}
        date_str = ctx.get("date_str") or today_str(self.timezone)

        title = str(packaging.get("best_title") or topic.get("title") or research.get("topic") or "space")
        topic_name = str(topic.get("title") or research.get("topic") or "space")
        facts = list(research.get("facts", []) or [])
        if not facts and topic.get("facts"):
            facts = [{"text": str(f), "source": "topic"} for f in topic["facts"]]

        duration_sec = int(self.length_min * 60)
        target_words = int(clamp(self.length_min * 135, MIN_WORDS, MAX_WORDS))

        day_of_year = date.fromisoformat(date_str).timetuple().tm_yday if len(date_str) == 10 else 1
        template = HOOK_TEMPLATES[day_of_year % len(HOOK_TEMPLATES)]
        question = f"Why does {topic_name.lower()} change everything we thought we knew?"
        hook = template.format(title=title, topic=topic_name, question=question)
        if not hook.endswith((".", "?", "!")):
            hook += "."

        best_concept = packaging.get("best_thumbnail_concept") or {}
        first_visual = str(
            best_concept.get("one_sentence")
            or best_concept.get("hero_object")
            or VISUALS[0]
        )

        full_text = ""
        ai_prompt = (
            f"Write a {self.length_min}-minute YouTube script ({target_words} words) titled exactly: {title}. "
            f"First sentence must be the title verbatim. Topic: {topic_name}. "
            f"Use ONLY these verified facts (do not invent any): "
            + "; ".join(f.get("text", "") for f in facts[:8])
            + ". Structure: 0-1min promise + stakes + one curiosity question answered only at the payoff; "
            "1-3min escalation; 3min re-hook spectacle; 3-6min simple facts; 6min second re-hook; "
            "back half deeper explanation; payoff in the last 30 seconds, then a hard cut with NO outro. "
            f"Curiosity question: {question}"
        )
        ai_text = self._ai_text(ai_prompt)
        if ai_text and _word_count(ai_text) >= 800:
            # Enforce first sentence = title verbatim.
            if not ai_text.startswith(title):
                ai_text = f"{title}. {ai_text}"
            full_text = ai_text
            self.logger.info("Script drafted with AI (%d words).", _word_count(full_text))
        else:
            if ai_text:
                self.logger.warning("AI script too short (%d words); using deterministic builder.", _word_count(ai_text))
            full_text = self._deterministic_script(title, hook, question, facts, target_words)
            self.logger.info("Script built deterministically (%d words).", _word_count(full_text))

        # Guarantee the payoff is present and the script ends on it.
        if "Here is the answer" not in full_text:
            payoff_fact = facts[0]["text"] if facts else "Space still holds answers we have only begun to find."
            full_text = full_text.rstrip() + f" Here is the answer. {question} {payoff_fact} That is the payoff."

        scenes = self._build_scenes(full_text, duration_sec, first_visual)
        chapters = self._build_chapters(duration_sec, question)

        ctx["script"] = {
            "full_text": full_text,
            "word_count": _word_count(full_text),
            "scenes": scenes,
            "hook": hook,
            "chapters": chapters,
            "title": title,
            "duration_sec": duration_sec,
            "curiosity_question": question,
        }
        self.logger.info(
            "Script complete: %d words, %d scenes, %d chapters.",
            _word_count(full_text), len(scenes), len(chapters),
        )
        return ctx
