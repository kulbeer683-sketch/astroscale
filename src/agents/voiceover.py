"""VoiceoverAgent — narration audio from the script.

Order: Edge-TTS first (free, neural voices, per-emotion rate/pitch),
then gTTS, then a valid silent WAV written with stdlib ``wave`` so the
pipeline never crashes. Audio is synthesised per scene and concatenated
(with MoviePy when available, otherwise byte concatenation plus a
duration estimate from character count at 800 chars/min).

Channel-identity rule: this module contains no channel name or channel id.
Any channel identity comes from ``settings.youtube_channel_id`` (empty by
default) or from the YouTube API at runtime.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import re
import struct
import wave
from pathlib import Path

try:
    from config.settings import Settings, load_settings
except Exception:  # pragma: no cover
    Settings = None  # type: ignore

    def load_settings():  # type: ignore
        return None

try:
    from src.utils import ensure_dir, safe_filename, setup_logging, today_str
except Exception:  # pragma: no cover
    def setup_logging(name=None):  # type: ignore
        return logging.getLogger(name or __name__)

    def ensure_dir(path):  # type: ignore
        Path(path).mkdir(parents=True, exist_ok=True)
        return Path(path)

    def safe_filename(text, max_len=80):  # type: ignore
        text = re.sub(r"[^A-Za-z0-9\-_ ]+", "", str(text)).strip().replace(" ", "-")
        return text[:max_len] or "untitled"

    def today_str(tz=None):  # type: ignore
        from datetime import date
        return date.today().isoformat()

try:
    import edge_tts  # type: ignore
except Exception:  # pragma: no cover
    edge_tts = None

try:
    from gtts import gTTS  # type: ignore
except Exception:  # pragma: no cover
    gTTS = None

try:
    from moviepy.editor import AudioFileClip, concatenate_audioclips  # type: ignore
except Exception:  # pragma: no cover
    AudioFileClip = None
    concatenate_audioclips = None

logger = setup_logging(__name__)

CHARS_PER_MIN = 800  # duration estimate fallback
SAMPLE_RATE = 22050

# Per-emotion prosody: (voice, rate, pitch). Awe is slow, tension is fast.
EMOTION_PROSODY = {
    "awe": ("en-US-GuyNeural", "-10%", "-2Hz"),
    "wonder": ("en-US-AriaNeural", "-5%", "+0Hz"),
    "curiosity": ("en-US-AriaNeural", "+0%", "+2Hz"),
    "tension": ("en-US-GuyNeural", "+12%", "+2Hz"),
    "shock": ("en-US-GuyNeural", "+8%", "+4Hz"),
}
DEFAULT_VOICE = "en-US-GuyNeural"


def _estimate_duration_sec(text: str) -> float:
    chars = max(1, len(str(text or "")))
    return round(chars / CHARS_PER_MIN * 60.0, 2)


def _write_silent_wav(path: Path, duration_sec: float) -> Path:
    """Write a valid silent WAV of the requested duration (stdlib only)."""
    frames = max(1, int(SAMPLE_RATE * max(0.5, duration_sec)))
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(SAMPLE_RATE)
        silence = struct.pack("<h", 0)
        chunk = silence * 4096
        remaining = frames
        while remaining > 0:
            take = min(4096, remaining)
            wav.writeframes(chunk[: take * 2])
            remaining -= take
    return path


class VoiceoverAgent:
    """Synthesise the script narration into one audio file."""

    def __init__(self, settings):
        self.settings = settings
        self.logger = logger
        self.base_dir = Path(getattr(settings, "base_dir", Path.cwd()))
        self.output_dir = Path(getattr(settings, "output_dir", self.base_dir / "output"))
        self.timezone = getattr(settings, "timezone", "America/New_York")

    # -- Edge-TTS ---------------------------------------------------------
    async def _edge_tts_chunk(self, text: str, out_path: Path, emotion: str) -> bool:
        voice, rate, pitch = EMOTION_PROSODY.get(emotion, (DEFAULT_VOICE, "+0%", "+0Hz"))
        communicate = edge_tts.Communicate(text, voice=voice, rate=rate, pitch=pitch)
        await communicate.save(str(out_path))
        return out_path.exists() and out_path.stat().st_size > 0

    def _synth_edge_tts(self, chunks: list, work_dir: Path) -> list:
        paths = []
        for i, (text, emotion) in enumerate(chunks):
            out_path = work_dir / f"chunk-{i:03d}.mp3"
            try:
                asyncio.run(self._edge_tts_chunk(text, out_path, emotion))
                if out_path.exists() and out_path.stat().st_size > 0:
                    paths.append(out_path)
                else:
                    self.logger.warning("Edge-TTS produced an empty chunk %d.", i)
            except Exception as exc:
                self.logger.warning("Edge-TTS chunk %d failed: %s", i, exc)
        return paths

    # -- gTTS ---------------------------------------------------------------
    def _synth_gtts(self, chunks: list, work_dir: Path) -> list:
        paths = []
        for i, (text, _emotion) in enumerate(chunks):
            out_path = work_dir / f"chunk-{i:03d}.mp3"
            try:
                gTTS(text=text, lang="en").save(str(out_path))
                if out_path.exists() and out_path.stat().st_size > 0:
                    paths.append(out_path)
            except Exception as exc:
                self.logger.warning("gTTS chunk %d failed: %s", i, exc)
        return paths

    # -- concatenation --------------------------------------------------------
    def _concat_moviepy(self, chunk_paths: list, final_path: Path) -> float | None:
        if AudioFileClip is None or concatenate_audioclips is None:
            return None
        try:
            clips = [AudioFileClip(str(p)) for p in chunk_paths]
            duration = sum(float(c.duration) for c in clips)
            final = concatenate_audioclips(clips)
            final.write_audiofile(str(final_path), logger=None)
            for clip in clips:
                clip.close()
            final.close()
            return round(duration, 2)
        except Exception as exc:
            self.logger.warning("MoviePy audio concat failed: %s", exc)
            return None

    def _concat_bytes(self, chunk_paths: list, final_path: Path) -> None:
        with open(final_path, "wb") as out:
            for path in chunk_paths:
                out.write(path.read_bytes())

    def run(self, ctx: dict) -> dict:
        ctx = dict(ctx or {})
        script = ctx.get("script") or {}
        full_text = str(script.get("full_text", "") or "")
        scenes = list(script.get("scenes", []) or [])
        topic = ctx.get("topic") or {}
        slug = safe_filename(
            str(topic.get("slug") or topic.get("title") or "episode"), max_len=60
        )
        date_str = ctx.get("date_str") or today_str(self.timezone)

        audio_dir = ensure_dir(self.output_dir / "audio")
        work_dir = ensure_dir(audio_dir / f".tmp-{date_str}-{slug}")
        final_mp3 = audio_dir / f"{date_str}-{slug}.mp3"
        final_wav = audio_dir / f"{date_str}-{slug}.wav"

        if scenes:
            chunks = [
                (str(s.get("narration", "") or ""), str(s.get("emotion", "curiosity") or "curiosity"))
                for s in scenes
            ]
        elif full_text:
            chunks = [(full_text, "curiosity")]
        else:
            chunks = [("Space is full of wonders waiting to be explored.", "awe")]
        chunks = [(t, e) for (t, e) in chunks if t.strip()]
        if not chunks:
            chunks = [("Space is full of wonders waiting to be explored.", "awe")]

        estimated = round(sum(_estimate_duration_sec(t) for t, _ in chunks), 2)
        chunk_paths: list = []
        engine = "silent-wav"

        if edge_tts is not None:
            chunk_paths = self._synth_edge_tts(chunks, work_dir)
            if chunk_paths:
                engine = "edge-tts"
        if not chunk_paths and gTTS is not None:
            chunk_paths = self._synth_gtts(chunks, work_dir)
            if chunk_paths:
                engine = "gtts"

        audio_path: Path | None = None
        duration_sec = estimated
        if chunk_paths:
            duration = self._concat_moviepy(chunk_paths, final_mp3)
            if duration is not None:
                audio_path = final_mp3
                duration_sec = duration
            else:
                try:
                    self._concat_bytes(chunk_paths, final_mp3)
                    audio_path = final_mp3
                    duration_sec = estimated
                except Exception as exc:
                    self.logger.warning("Byte concat failed: %s", exc)
        if audio_path is None:
            # Last resort: valid silent WAV so the pipeline never crashes.
            self.logger.warning(
                "No TTS engine produced audio; writing a silent WAV fallback."
            )
            audio_path = _write_silent_wav(final_wav, estimated)
            duration_sec = round(estimated, 2)
            engine = "silent-wav"

        # Clean up per-chunk temp files.
        for path in work_dir.glob("chunk-*.mp3"):
            try:
                path.unlink()
            except Exception:
                pass
        try:
            work_dir.rmdir()
        except Exception:
            pass

        ctx["audio_path"] = str(audio_path)
        ctx["audio_duration_sec"] = float(duration_sec)
        ctx["audio_engine"] = engine
        self.logger.info(
            "Voiceover complete via %s: %s (%.1fs).", engine, audio_path, duration_sec
        )
        return ctx
