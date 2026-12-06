"""VideoEditorAgent — the LONG video (1920x1080, 24fps, MoviePy).

Per scene: background clip + text overlay + subtitles (first 90 chars of
narration), fade in/out. Backgrounds, in order: Pexels video search,
Pixabay video search, NASA image, generated Pillow starfield gradient.
Text overlays try MoviePy TextClip first and fall back to Pillow-rendered
text images when ImageMagick is missing. If MoviePy/ffmpeg are both
missing, a Pillow-frames + ffmpeg slideshow is attempted; if that is
impossible too, ctx gets video_path=None and an error (never a fake MP4,
never a crash) so the orchestrator can handle it.

Channel-identity rule: this module contains no channel name or channel id.
Any channel identity comes from ``settings.youtube_channel_id`` (empty by
default) or from the YouTube API at runtime.
"""

from __future__ import annotations

import json
import logging
import math
import os
import random
import re
import shutil
import subprocess
import tempfile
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
    import requests
except Exception:  # pragma: no cover
    requests = None  # type: ignore

try:
    from PIL import Image, ImageDraw, ImageFont  # type: ignore
except Exception:  # pragma: no cover
    Image = None  # type: ignore
    ImageDraw = None  # type: ignore
    ImageFont = None  # type: ignore

try:
    from moviepy.editor import (  # type: ignore
        AudioFileClip,
        ColorClip,
        CompositeVideoClip,
        ImageClip,
        TextClip,
        VideoFileClip,
        concatenate_videoclips,
    )
except Exception:  # pragma: no cover
    AudioFileClip = None
    ColorClip = None
    CompositeVideoClip = None
    ImageClip = None
    TextClip = None
    VideoFileClip = None
    concatenate_videoclips = None

logger = setup_logging(__name__)

WIDTH, HEIGHT, FPS = 1920, 1080, 24


def _slug(topic: dict) -> str:
    return safe_filename(str(topic.get("slug") or topic.get("title") or "episode"), max_len=60)


def _audio_duration_sec(path: str | None) -> float | None:
    """Measure an audio file's duration in seconds (ffprobe, else wave).

    Returns None when the file is missing or its duration cannot be read.
    The renderer needs the real audio length: scene timestamps are only
    estimates, and a video that ends before its narration is cut short.
    """
    if not path or not os.path.exists(str(path)):
        return None
    ffprobe = shutil.which("ffprobe")
    if ffprobe is not None:
        try:
            result = subprocess.run(
                [ffprobe, "-v", "error", "-show_entries", "format=duration",
                 "-of", "json", str(path)],
                capture_output=True, text=True, timeout=30,
            )
            duration = float(json.loads(result.stdout)["format"]["duration"])
            if duration > 0:
                return round(duration, 2)
        except Exception:  # noqa: BLE001 - fall through to the wave reader
            pass
    if str(path).lower().endswith(".wav"):
        try:
            import wave
            with wave.open(str(path), "rb") as wav:
                frames = wav.getnframes()
                rate = wav.getframerate() or 1
                return round(frames / float(rate), 2)
        except Exception:  # noqa: BLE001 - duration unknown, caller copes
            return None
    return None


def _rescale_scenes(scenes: list, target_total: float) -> list:
    """Scale scene start/end times so the timeline sums to ``target_total``.

    The scriptwriter caps each scene at ~5s and stretches only the LAST
    scene to fill the target duration, so the scene timestamps sum to far
    less than the narration (e.g. 403s of scenes vs 549s of audio). Without
    rescaling the render ends early, the narration is cut, and QA fails the
    video for being >20% off the target length. Scaling every scene
    proportionally keeps each visual on screen while its narration plays
    and makes the finished video exactly as long as the audio. Returns new
    dicts; the caller's scenes are not mutated.
    """
    if not scenes or not target_total or target_total <= 0:
        return scenes
    try:
        current_total = max(float(s.get("end_sec", 0.0) or 0.0) for s in scenes)
    except (TypeError, ValueError):
        return scenes
    if current_total <= 0:
        return scenes
    factor = float(target_total) / current_total
    scaled = []
    for scene in scenes:
        copy = dict(scene)
        copy["start_sec"] = round(float(scene.get("start_sec", 0.0) or 0.0) * factor, 2)
        copy["end_sec"] = round(float(scene.get("end_sec", 0.0) or 0.0) * factor, 2)
        scaled.append(copy)
    if scaled:
        scaled[-1]["end_sec"] = round(float(target_total), 2)
    return scaled


def _font(size: int):
    if ImageFont is None:
        return None
    for path in (
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ):
        try:
            if os.path.exists(path):
                return ImageFont.truetype(path, size)
        except Exception:
            continue
    try:
        return ImageFont.load_default()
    except Exception:
        return None


def _wrap_text(text: str, font, max_width: int, draw) -> list:
    words, lines, current = str(text or "").split(), [], ""
    for word in words:
        trial = f"{current} {word}".strip()
        width = draw.textlength(trial, font=font) if font else len(trial) * 10
        if width <= max_width or not current:
            current = trial
        else:
            lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines


def make_starfield(path: Path, width: int = WIDTH, height: int = HEIGHT,
                   seed: int = 42) -> Path:
    """Generate a starfield + nebula gradient background with Pillow."""
    if Image is None:
        raise RuntimeError("Pillow is required to generate a starfield background.")
    rng = random.Random(seed)
    img = Image.new("RGB", (width, height), (2, 4, 18))
    pixels = img.load()
    # Vertical gradient: deep blue at top to near-black at bottom.
    for y in range(height):
        t = y / max(1, height - 1)
        r = int(4 + 10 * t)
        g = int(6 + 14 * t)
        b = int(28 + 30 * (1 - t))
        for x in range(0, width, 8):
            pixels[x, y] = (r, g, b)
    draw = ImageDraw.Draw(img, "RGBA")
    # Nebula blobs: soft translucent ellipses.
    for _ in range(7):
        cx, cy = rng.randint(0, width), rng.randint(0, height)
        rx, ry = rng.randint(180, 520), rng.randint(120, 320)
        colour = rng.choice([(80, 40, 140), (20, 80, 160), (140, 40, 90), (30, 100, 120)])
        for step in range(5, 0, -1):
            alpha = 14 * step // 5
            draw.ellipse(
                [cx - rx * step // 5, cy - ry * step // 5,
                 cx + rx * step // 5, cy + ry * step // 5],
                fill=colour + (alpha,),
            )
    # Stars.
    for _ in range(700):
        x, y = rng.randint(0, width - 1), rng.randint(0, height - 1)
        brightness = rng.randint(150, 255)
        size = rng.choice([1, 1, 1, 2, 2, 3])
        draw.ellipse([x, y, x + size, y + size], fill=(brightness, brightness, brightness))
    img = img.convert("RGB")
    img.save(str(path), "PNG")
    return path


def make_text_image(text: str, path: Path, width: int = 1600,
                    font_size: int = 64, colour=(255, 255, 255)) -> Path:
    """Render wrapped text onto a transparent PNG with Pillow."""
    if Image is None:
        raise RuntimeError("Pillow is required to render text images.")
    font = _font(font_size)
    probe = Image.new("RGBA", (width, 10), (0, 0, 0, 0))
    draw = ImageDraw.Draw(probe)
    lines = _wrap_text(text, font, width - 40, draw)
    line_height = int(font_size * 1.25)
    height = max(10, line_height * len(lines) + 20)
    img = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    y = 10
    for line in lines:
        line_width = draw.textlength(line, font=font) if font else len(line) * 10
        x = (width - line_width) // 2
        # Drop shadow.
        draw.text((x + 3, y + 3), line, font=font, fill=(0, 0, 0, 220))
        draw.text((x, y), line, font=font, fill=colour + (255,))
        y += line_height
    img.save(str(path), "PNG")
    return path


class VideoEditorAgent:
    """Assemble the long-form video from script scenes."""

    def __init__(self, settings):
        self.settings = settings
        self.logger = logger
        self.base_dir = Path(getattr(settings, "base_dir", Path.cwd()))
        self.output_dir = Path(getattr(settings, "output_dir", self.base_dir / "output"))
        self.timezone = getattr(settings, "timezone", "America/New_York")
        self.pexels_api_key = getattr(settings, "pexels_api_key", "") or ""
        self.pixabay_api_key = getattr(settings, "pixabay_api_key", "") or ""
        self.nasa_api_key = getattr(settings, "nasa_api_key", "") or "DEMO_KEY"

    # -- stock backgrounds --------------------------------------------------
    def _download(self, url: str, dest: Path, headers: dict | None = None) -> Path | None:
        if requests is None or not url:
            return None
        try:
            resp = requests.get(url, headers=headers or {}, timeout=30, stream=True)
            if resp.status_code != 200:
                return None
            dest.parent.mkdir(parents=True, exist_ok=True)
            with open(dest, "wb") as fh:
                for chunk in resp.iter_content(8192):
                    fh.write(chunk)
            return dest if dest.exists() and dest.stat().st_size > 0 else None
        except Exception as exc:
            self.logger.debug("Download failed for %s: %s", url, exc)
            return None

    def _pexels_video(self, query: str, work_dir: Path) -> Path | None:
        if not self.pexels_api_key or requests is None:
            return None
        try:
            resp = requests.get(
                "https://api.pexels.com/videos/search",
                params={"query": query, "per_page": 3, "orientation": "landscape", "size": "large"},
                headers={"Authorization": self.pexels_api_key},
                timeout=20,
            )
            if resp.status_code != 200:
                return None
            for video in resp.json().get("videos", []) or []:
                files = video.get("video_files", []) or []
                files = [f for f in files if f.get("link")]
                if not files:
                    continue
                files.sort(key=lambda f: f.get("width", 0), reverse=True)
                dest = work_dir / "pexels-bg.mp4"
                got = self._download(files[0]["link"], dest)
                if got:
                    return got
        except Exception as exc:
            self.logger.debug("Pexels search failed: %s", exc)
        return None

    def _pixabay_video(self, query: str, work_dir: Path) -> Path | None:
        if not self.pixabay_api_key or requests is None:
            return None
        try:
            resp = requests.get(
                "https://pixabay.com/api/videos/",
                params={"key": self.pixabay_api_key, "q": query, "per_page": 3,
                        "video_type": "film", "min_width": 1280},
                timeout=20,
            )
            if resp.status_code != 200:
                return None
            for hit in resp.json().get("hits", []) or []:
                videos = hit.get("videos", {}) or {}
                large = videos.get("large") or videos.get("medium") or {}
                url = large.get("url", "")
                if not url:
                    continue
                dest = work_dir / "pixabay-bg.mp4"
                got = self._download(url, dest)
                if got:
                    return got
        except Exception as exc:
            self.logger.debug("Pixabay search failed: %s", exc)
        return None

    def _nasa_image(self, query: str, work_dir: Path) -> Path | None:
        if requests is None:
            return None
        try:
            resp = requests.get(
                "https://images-api.nasa.gov/search",
                params={"q": query, "media_type": "image", "page_size": 3},
                timeout=20,
            )
            if resp.status_code != 200:
                return None
            for item in resp.json().get("collection", {}).get("items", []) or []:
                href = item.get("href", "")
                if not href:
                    continue
                asset = requests.get(href, timeout=20)
                if asset.status_code != 200:
                    continue
                candidates = [u for u in asset.json() if u.lower().endswith((".jpg", ".png"))]
                if not candidates:
                    continue
                dest = work_dir / "nasa-bg.jpg"
                got = self._download(candidates[0], dest)
                if got:
                    return got
        except Exception as exc:
            self.logger.debug("NASA image lookup failed: %s", exc)
        return None

    def _background_image(self, query: str, work_dir: Path, seed: int) -> Path:
        """Guaranteed background: NASA image, else generated starfield."""
        got = self._nasa_image(query, work_dir)
        if got:
            return got
        dest = work_dir / "starfield.png"
        return make_starfield(dest, seed=seed)

    # -- MoviePy path ---------------------------------------------------------
    def _text_clip(self, text: str, duration: float, work_dir: Path, index: int):
        """TextClip with Pillow fallback when ImageMagick is missing."""
        if TextClip is not None:
            try:
                clip = TextClip(
                    text, fontsize=64, color="white", font="DejaVu-Sans-Bold",
                    method="caption", size=(1600, None), stroke_color="black",
                    stroke_width=2,
                )
                return clip.set_duration(duration).set_position(("center", 0.72), relative=True)
            except Exception as exc:
                self.logger.debug("TextClip failed, falling back to Pillow text: %s", exc)
        if ImageClip is not None:
            path = work_dir / f"text-{index:03d}.png"
            make_text_image(text, path)
            return (
                ImageClip(str(path)).set_duration(duration)
                .set_position(("center", 0.72), relative=True)
            )
        return None

    def _build_moviepy(self, scenes: list, audio_path: str | None,
                       bg_video: Path | None, bg_image: Path,
                       out_path: Path, work_dir: Path) -> float:
        clips = []
        total_duration = 0.0
        for i, scene in enumerate(scenes):
            start = float(scene.get("start_sec", total_duration))
            end = float(scene.get("end_sec", start + 4.0))
            duration = max(1.0, end - start)
            total_duration = end
            narration = str(scene.get("narration", "") or "")
            subtitle = narration[:90].strip()
            if bg_video is not None and VideoFileClip is not None:
                try:
                    bg = VideoFileClip(str(bg_video))
                    if bg.duration >= duration:
                        offset = (i * 7) % max(1, int(bg.duration - duration))
                        bg = bg.subclip(offset, offset + duration)
                    else:
                        bg = bg.loop(duration=duration)
                    bg = bg.resize((WIDTH, HEIGHT))
                except Exception as exc:
                    self.logger.debug("Background video clip failed: %s", exc)
                    bg = ImageClip(str(bg_image)).set_duration(duration).resize((WIDTH, HEIGHT))
            else:
                bg = ImageClip(str(bg_image)).set_duration(duration).resize((WIDTH, HEIGHT))
            layers = [bg]
            overlay = self._text_clip(subtitle, duration, work_dir, i)
            if overlay is not None:
                layers.append(overlay)
            clip = CompositeVideoClip(layers, size=(WIDTH, HEIGHT)).set_duration(duration)
            clip = clip.fadein(0.3).fadeout(0.3)
            clips.append(clip)
        if not clips:
            raise RuntimeError("No scenes to render.")
        final = concatenate_videoclips(clips, method="chain")
        audio = None
        if audio_path and os.path.exists(audio_path) and AudioFileClip is not None:
            try:
                audio = AudioFileClip(audio_path)
                final = final.set_audio(audio)
            except Exception as exc:
                self.logger.warning("Could not attach audio %s: %s", audio_path, exc)
        final.write_videofile(
            str(out_path), fps=FPS, codec="libx264", audio_codec="aac",
            preset="ultrafast", logger=None, threads=4,
        )
        duration = float(final.duration)
        final.close()
        for clip in clips:
            clip.close()
        return duration

    # -- ffmpeg slideshow fallback ---------------------------------------------
    def _build_ffmpeg_slideshow(self, scenes: list, audio_path: str | None,
                                bg_image: Path, out_path: Path, work_dir: Path) -> float:
        ffmpeg = shutil.which("ffmpeg")
        if ffmpeg is None or Image is None:
            raise RuntimeError("Neither MoviePy nor ffmpeg is available to render video.")
        frames_dir = ensure_dir(work_dir / "frames")
        total = 0.0
        concat_lines = []
        last_frame_path = None
        for i, scene in enumerate(scenes):
            start = float(scene.get("start_sec", total))
            end = float(scene.get("end_sec", start + 4.0))
            duration = max(1.0, end - start)
            total = end
            frame = Image.open(str(bg_image)).convert("RGB").resize((WIDTH, HEIGHT))
            draw = ImageDraw.Draw(frame, "RGBA")
            draw.rectangle([0, HEIGHT - 220, WIDTH, HEIGHT], fill=(0, 0, 0, 160))
            font = _font(48)
            lines = _wrap_text(str(scene.get("narration", ""))[:90], font, WIDTH - 160, draw)
            y = HEIGHT - 200
            for line in lines:
                draw.text((80, y), line, font=font, fill=(255, 255, 255))
                y += 60
            frame_path = frames_dir / f"frame-{i:03d}.png"
            frame.save(str(frame_path), "PNG")
            concat_lines.append(f"file '{frame_path}'\nduration {duration:.2f}\n")
            last_frame_path = frame_path
        # ffmpeg's concat demuxer ignores the duration of the LAST file
        # unless it is listed again: repeat the final frame with no
        # duration so its duration above is honoured. Without this the
        # render silently ends one scene early.
        if concat_lines:
            concat_lines.append(f"file '{last_frame_path}'\n")
        concat_path = work_dir / "concat.txt"
        concat_path.write_text("".join(concat_lines), encoding="utf-8")
        # NOTE: all inputs must come before all output options. An earlier
        # version put -vf/-r before the audio -i, which ffmpeg rejects
        # ("cannot be applied to input url ...") and the render failed.
        has_audio = bool(audio_path and os.path.exists(audio_path))
        cmd = [ffmpeg, "-y", "-f", "concat", "-safe", "0", "-i", str(concat_path)]
        if has_audio:
            cmd += ["-i", str(audio_path)]
        cmd += [
            "-vf",
            f"scale={WIDTH}:{HEIGHT},format=yuv420p",
            "-r",
            str(FPS),
            "-c:v",
            "libx264",
            "-preset",
            "medium",
        ]
        if has_audio:
            cmd += ["-shortest", "-c:a", "aac"]
        cmd += [str(out_path)]
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=1800)
        if result.returncode != 0 or not out_path.exists():
            raise RuntimeError(f"ffmpeg slideshow failed: {result.stderr[-500:]}")
        return round(total, 2)

    def run(self, ctx: dict) -> dict:
        ctx = dict(ctx or {})
        script = ctx.get("script") or {}
        scenes = list(script.get("scenes", []) or [])
        topic = ctx.get("topic") or {}
        date_str = ctx.get("date_str") or today_str(self.timezone)
        slug = _slug(topic)
        query = str((topic.get("keywords") or ["space"])[0] if topic.get("keywords") else "space")

        videos_dir = ensure_dir(self.output_dir / "videos")
        out_path = videos_dir / f"{date_str}-{slug}.mp4"
        work_dir = ensure_dir(self.output_dir / "videos" / f".tmp-{date_str}-{slug}")
        audio_path = ctx.get("audio_path")

        if not scenes:
            ctx["video_path"] = None
            ctx["video_duration_sec"] = 0.0
            ctx["video_error"] = "No script scenes to render."
            self.logger.error("Video edit aborted: no scenes.")
            return ctx

        # Scene timestamps are estimates (each scene is capped at ~5s, so
        # they sum to far less than the narration). Rescale the timeline
        # to the real audio length so the finished video is exactly as
        # long as its narration — otherwise the render ends early, the
        # narration is cut, and QA fails the video for being >20% off
        # the target length. Only this agent's local copy is rescaled;
        # ctx["script"]["scenes"] is left untouched for the Shorts editor.
        audio_duration = _audio_duration_sec(audio_path)
        if audio_duration:
            scenes = _rescale_scenes(scenes, audio_duration)
            self.logger.info(
                "Rescaled %d scenes to the %.1fs narration.", len(scenes), audio_duration
            )

        try:
            bg_video = self._pexels_video(query, work_dir) or self._pixabay_video(query, work_dir)
            bg_image = self._background_image(query, work_dir, seed=hash(slug) % 10000)
            duration = None
            if concatenate_videoclips is not None:
                duration = self._build_moviepy(scenes, audio_path, bg_video, bg_image, out_path, work_dir)
            else:
                self.logger.warning("MoviePy unavailable; using ffmpeg slideshow fallback.")
                duration = self._build_ffmpeg_slideshow(scenes, audio_path, bg_image, out_path, work_dir)
            ctx["video_path"] = str(out_path)
            ctx["video_duration_sec"] = float(duration)
            ctx.pop("video_error", None)
            self.logger.info("Long video rendered: %s (%.1fs).", out_path, duration)
        except Exception as exc:
            self.logger.error("Video rendering failed: %s", exc)
            ctx["video_path"] = None
            ctx["video_duration_sec"] = 0.0
            ctx["video_error"] = str(exc)
        finally:
            shutil.rmtree(work_dir, ignore_errors=True)
        return ctx
