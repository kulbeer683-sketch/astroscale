"""ShortsEditorAgent — SHORTS only (vertical 1080x1920).

Builds 3 Shorts from the script scenes (or from the long video when
present):
  (a) hook clip — the first 45 seconds,
  (b) one mind-blowing fact — 45 seconds,
  (c) subscribe / milestone CTA clip — 30 seconds.

Each Short has a 1-second hook text on screen, large centred burned-in
captions, and a loopable ending (the last second repeats the first
visual idea). Backgrounds reuse the same fallbacks as the long-video
editor: Pexels, Pixabay, NASA image, generated Pillow starfield.

Channel-identity rule: this module contains no channel name or channel id.
Any channel identity comes from ``settings.youtube_channel_id`` (empty by
default) or from the YouTube API at runtime.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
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
    from src.agents.video_editor import (  # type: ignore
        make_starfield,
        make_text_image,
        _font,
        _wrap_text,
    )
except Exception:  # pragma: no cover
    make_starfield = None  # type: ignore
    make_text_image = None  # type: ignore
    _font = None  # type: ignore
    _wrap_text = None  # type: ignore

try:
    from PIL import Image, ImageDraw  # type: ignore
except Exception:  # pragma: no cover
    Image = None  # type: ignore
    ImageDraw = None  # type: ignore

try:
    from moviepy.editor import (  # type: ignore
        AudioFileClip,
        CompositeVideoClip,
        ImageClip,
        TextClip,
        VideoFileClip,
        concatenate_videoclips,
    )
except Exception:  # pragma: no cover
    AudioFileClip = None
    CompositeVideoClip = None
    ImageClip = None
    TextClip = None
    VideoFileClip = None
    concatenate_videoclips = None

logger = setup_logging(__name__)

WIDTH, HEIGHT, FPS = 1080, 1920, 24


def _fallback_starfield(path: Path, seed: int = 7) -> Path:
    """Starfield fallback when video_editor helpers are unavailable."""
    if make_starfield is not None:
        return make_starfield(path, width=WIDTH, height=HEIGHT, seed=seed)
    if Image is None:
        raise RuntimeError("Pillow is required to generate a Shorts background.")
    import random
    rng = random.Random(seed)
    img = Image.new("RGB", (WIDTH, HEIGHT), (2, 4, 18))
    draw = ImageDraw.Draw(img)
    for _ in range(500):
        x, y = rng.randint(0, WIDTH - 1), rng.randint(0, HEIGHT - 1)
        b = rng.randint(150, 255)
        draw.ellipse([x, y, x + 2, y + 2], fill=(b, b, b))
    img.save(str(path), "PNG")
    return path


class ShortsEditorAgent:
    """Cut three vertical Shorts from the script / long video."""

    def __init__(self, settings):
        self.settings = settings
        self.logger = logger
        self.base_dir = Path(getattr(settings, "base_dir", Path.cwd()))
        self.output_dir = Path(getattr(settings, "output_dir", self.base_dir / "output"))
        self.timezone = getattr(settings, "timezone", "America/New_York")

    # -- segment selection ---------------------------------------------------
    def _segments(self, scenes: list, script: dict, research: dict) -> list:
        """Return [(kind, title, hook_text, scene_slice, duration_sec)]."""
        facts = [f.get("text", "") for f in (research.get("facts", []) or []) if f.get("text")]
        hook_text = str(script.get("hook", "") or "Wait for it...")[:80]
        title = str(script.get("title", "") or "space")

        def take(start_sec: float, want_sec: float):
            picked, total = [], 0.0
            for scene in scenes:
                s_start = float(scene.get("start_sec", 0))
                s_end = float(scene.get("end_sec", s_start + 4))
                if s_end <= start_sec:
                    continue
                picked.append(scene)
                total = max(total, s_end - start_sec)
                if total >= want_sec:
                    break
            return picked

        fact_text = facts[1] if len(facts) > 1 else (facts[0] if facts else title)
        fact_title = re.sub(r"\s+", " ", fact_text).strip()
        if len(fact_title) > 90:
            fact_title = fact_title[:87].rsplit(" ", 1)[0] + "..."

        return [
            (
                "hook",
                f"{title} #shorts",
                hook_text,
                take(0, 45),
                45.0,
            ),
            (
                "fact",
                f"{fact_title} #shorts",
                "One fact will blow your mind.",
                take(45, 45) or take(0, 45),
                45.0,
            ),
            (
                "cta",
                "Subscribe for more space discoveries #shorts",
                "Subscribe so you never miss the next discovery.",
                take(90, 30) or take(0, 30),
                30.0,
            ),
        ]

    # -- MoviePy path ----------------------------------------------------------
    def _caption_clip(self, text: str, duration: float, work_dir: Path, index: int, big: bool = False):
        size = 84 if big else 64
        if TextClip is not None:
            try:
                clip = TextClip(
                    text, fontsize=size, color="white", font="DejaVu-Sans-Bold",
                    method="caption", size=(900, None), stroke_color="black",
                    stroke_width=3,
                )
                return clip.set_duration(duration).set_position(("center", 0.55), relative=True)
            except Exception as exc:
                self.logger.debug("TextClip failed, Pillow fallback: %s", exc)
        if ImageClip is not None and make_text_image is not None:
            path = work_dir / f"cap-{index:03d}.png"
            make_text_image(text, path, width=900, font_size=size)
            return (
                ImageClip(str(path)).set_duration(duration)
                .set_position(("center", 0.55), relative=True)
            )
        return None

    def _build_one_moviepy(self, segment_scenes: list, hook_text: str,
                           bg_image: Path, out_path: Path, work_dir: Path,
                           target_sec: float, audio_path: str | None) -> float:
        clips = []
        total = 0.0
        for i, scene in enumerate(segment_scenes):
            start = float(scene.get("start_sec", total))
            end = float(scene.get("end_sec", start + 4.0))
            duration = max(1.0, end - start)
            if total + duration > target_sec:
                duration = max(1.0, target_sec - total)
            total += duration
            narration = str(scene.get("narration", "") or "")
            bg = ImageClip(str(bg_image)).set_duration(duration).resize((WIDTH, HEIGHT))
            layers = [bg]
            caption = self._caption_clip(narration[:90], duration, work_dir, i)
            if caption is not None:
                layers.append(caption)
            if i == 0:
                hook_clip = self._caption_clip(hook_text[:80], min(1.0, duration), work_dir, 900 + i, big=True)
                if hook_clip is not None:
                    layers.append(hook_clip)
            clip = CompositeVideoClip(layers, size=(WIDTH, HEIGHT)).set_duration(duration)
            clips.append(clip)
            if total >= target_sec:
                break
        if not clips:
            raise RuntimeError("No scenes available for this Short.")
        # Loopable ending: repeat the first visual idea for the final second.
        loop_bg = ImageClip(str(bg_image)).set_duration(1.0).resize((WIDTH, HEIGHT))
        end_caption = self._caption_clip(hook_text[:80], 1.0, work_dir, 999, big=True)
        end_layers = [loop_bg] + ([end_caption] if end_caption is not None else [])
        clips.append(CompositeVideoClip(end_layers, size=(WIDTH, HEIGHT)).set_duration(1.0))
        total += 1.0
        final = concatenate_videoclips(clips, method="chain")
        if audio_path and os.path.exists(audio_path) and AudioFileClip is not None:
            try:
                audio = AudioFileClip(audio_path)
                if audio.duration >= total:
                    audio = audio.subclip(0, total)
                final = final.set_audio(audio)
            except Exception as exc:
                self.logger.warning("Could not attach audio to Short: %s", exc)
        final.write_videofile(
            str(out_path), fps=FPS, codec="libx264", audio_codec="aac",
            preset="ultrafast", logger=None, threads=4,
        )
        duration = float(final.duration)
        final.close()
        for clip in clips:
            clip.close()
        return duration

    # -- ffmpeg slideshow fallback ----------------------------------------------
    def _build_one_ffmpeg(self, segment_scenes: list, hook_text: str,
                          bg_image: Path, out_path: Path, work_dir: Path,
                          target_sec: float) -> float:
        ffmpeg = shutil.which("ffmpeg")
        if ffmpeg is None or Image is None:
            raise RuntimeError("Neither MoviePy nor ffmpeg is available to render Shorts.")
        frames_dir = ensure_dir(work_dir / f"frames-{out_path.stem}")
        total = 0.0
        lines = []
        for i, scene in enumerate(segment_scenes):
            start = float(scene.get("start_sec", total))
            end = float(scene.get("end_sec", start + 4.0))
            duration = max(1.0, end - start)
            if total + duration > target_sec:
                duration = max(1.0, target_sec - total)
            total += duration
            frame = Image.open(str(bg_image)).convert("RGB").resize((WIDTH, HEIGHT))
            draw = ImageDraw.Draw(frame, "RGBA")
            draw.rectangle([0, 700, WIDTH, 1300], fill=(0, 0, 0, 150))
            font = _font(72) if _font is not None else None
            text = str(scene.get("narration", ""))[:90]
            wrap = _wrap_text(text, font, WIDTH - 160, draw) if _wrap_text else [text]
            y = 760
            for line in wrap:
                draw.text((80, y), line, font=font, fill=(255, 255, 255))
                y += 90
            if i == 0:
                draw.text((80, 300), hook_text[:40], font=font, fill=(255, 220, 0))
            frame_path = frames_dir / f"frame-{i:03d}.png"
            frame.save(str(frame_path), "PNG")
            lines.append(f"file '{frame_path}'\nduration {duration:.2f}\n")
            if total >= target_sec:
                break
        # Loopable ending: one extra second of the first frame idea.
        first = frames_dir / "frame-000.png"
        if first.exists():
            lines.append(f"file '{first}'\nduration 1.00\n")
            total += 1.0
        concat_path = work_dir / f"concat-{out_path.stem}.txt"
        concat_path.write_text("".join(lines), encoding="utf-8")
        cmd = [
            ffmpeg, "-y", "-f", "concat", "-safe", "0", "-i", str(concat_path),
            "-vf", f"scale={WIDTH}:{HEIGHT},format=yuv420p", "-r", str(FPS),
            "-c:v", "libx264", "-preset", "medium", str(out_path),
        ]
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=1200)
        if result.returncode != 0 or not out_path.exists():
            raise RuntimeError(f"ffmpeg Short failed: {result.stderr[-500:]}")
        return round(total, 2)

    def run(self, ctx: dict) -> dict:
        ctx = dict(ctx or {})
        script = ctx.get("script") or {}
        research = ctx.get("research") or {}
        topic = ctx.get("topic") or {}
        scenes = list(script.get("scenes", []) or [])
        date_str = ctx.get("date_str") or today_str(self.timezone)
        slug = safe_filename(str(topic.get("slug") or topic.get("title") or "episode"), max_len=60)

        videos_dir = ensure_dir(self.output_dir / "videos")
        work_dir = ensure_dir(self.output_dir / "videos" / f".tmp-shorts-{date_str}-{slug}")
        audio_path = ctx.get("audio_path")

        if not scenes:
            ctx["shorts"] = []
            ctx["shorts_error"] = "No script scenes to cut Shorts from."
            self.logger.error("Shorts aborted: no scenes.")
            return ctx

        bg_image = _fallback_starfield(work_dir / "short-bg.png", seed=hash(slug) % 10000)
        shorts = []
        segments = self._segments(scenes, script, research)
        # Shorts-only runs (SHORTS_ONLY=1) publish one Short per slot, so
        # the orchestrator passes short_kinds=["hook"] / ["fact"] / ["cta"]
        # to build only that segment instead of all three.
        wanted = ctx.get("short_kinds")
        if wanted:
            wanted = {str(k).strip().lower() for k in wanted}
            segments = [s for s in segments if s[0] in wanted]
            if not segments:
                ctx["shorts"] = []
                ctx["shorts_error"] = "No Shorts segments match short_kinds={}.".format(sorted(wanted))
                self.logger.error("Shorts aborted: %s", ctx["shorts_error"])
                return ctx
        for idx, (kind, title, hook_text, seg_scenes, target_sec) in enumerate(segments, start=1):
            out_path = videos_dir / f"{date_str}-{slug}-short{idx}.mp4"
            try:
                if concatenate_videoclips is not None:
                    duration = self._build_one_moviepy(
                        seg_scenes, hook_text, bg_image, out_path, work_dir, target_sec, audio_path
                    )
                else:
                    self.logger.warning("MoviePy unavailable for Short %d; using ffmpeg fallback.", idx)
                    duration = self._build_one_ffmpeg(
                        seg_scenes, hook_text, bg_image, out_path, work_dir, target_sec
                    )
                shorts.append(
                    {"path": str(out_path), "duration_sec": float(duration), "title": title, "kind": kind}
                )
                self.logger.info("Short %d (%s) rendered: %s (%.1fs).", idx, kind, out_path, duration)
            except Exception as exc:
                self.logger.error("Short %d (%s) failed: %s", idx, kind, exc)
                shorts.append(
                    {"path": None, "duration_sec": 0.0, "title": title, "kind": kind, "error": str(exc)}
                )
        shutil.rmtree(work_dir, ignore_errors=True)
        ctx["shorts"] = shorts
        return ctx
