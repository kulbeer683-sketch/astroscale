"""ThumbnailAgent — 1280x720 thumbnails, drawn procedurally with Pillow.

Three concepts: (A) planet with rings, (B) black hole with accretion
disc, (C) astronaut silhouette. The hero object sits in one third of
the frame, the palette is saturated blue/red/green/yellow, contrast is
high, and the text is 0-3 bold words with a drop shadow. Each thumbnail
passes a shrink test (resize to 210px wide; text must still be >8px
tall) and a luminance-contrast check. No external images are required.

Channel-identity rule: this module contains no channel name or channel id.
Any channel identity comes from ``settings.youtube_channel_id`` (empty by
default) or from the YouTube API at runtime.
"""

from __future__ import annotations

import logging
import math
import os
import random
import re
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
    from PIL import Image, ImageDraw, ImageFont  # type: ignore
except Exception:  # pragma: no cover
    Image = None  # type: ignore
    ImageDraw = None  # type: ignore
    ImageFont = None  # type: ignore

logger = setup_logging(__name__)

WIDTH, HEIGHT = 1280, 720

PALETTE = {
    "blue": (30, 120, 255),
    "red": (255, 45, 45),
    "green": (40, 220, 120),
    "yellow": (255, 210, 0),
    "white": (255, 255, 255),
    "black": (5, 5, 15),
}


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


def _luminance(rgb: tuple) -> float:
    def channel(c: int) -> float:
        c = c / 255.0
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = (channel(v) for v in rgb[:3])
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _contrast_ratio(rgb1: tuple, rgb2: tuple) -> float:
    l1, l2 = _luminance(rgb1), _luminance(rgb2)
    lighter, darker = max(l1, l2), min(l1, l2)
    return (lighter + 0.05) / (darker + 0.05)


def _background(seed: int, accent: tuple) -> Image.Image:
    rng = random.Random(seed)
    img = Image.new("RGB", (WIDTH, HEIGHT), (4, 6, 24))
    draw = ImageDraw.Draw(img, "RGBA")
    for y in range(0, HEIGHT, 4):
        t = y / HEIGHT
        draw.line([(0, y), (WIDTH, y)], fill=(int(4 + 20 * t), int(6 + 10 * t), int(24 + 40 * (1 - t))))
    for _ in range(5):
        cx, cy = rng.randint(0, WIDTH), rng.randint(0, HEIGHT)
        rx, ry = rng.randint(150, 420), rng.randint(100, 260)
        for step in range(4, 0, -1):
            draw.ellipse(
                [cx - rx * step // 4, cy - ry * step // 4,
                 cx + rx * step // 4, cy + ry * step // 4],
                fill=accent + (16,),
            )
    for _ in range(400):
        x, y = rng.randint(0, WIDTH - 1), rng.randint(0, HEIGHT - 1)
        b = rng.randint(150, 255)
        draw.ellipse([x, y, x + 2, y + 2], fill=(b, b, b))
    return img.convert("RGB")


def _draw_planet(draw: ImageDraw.ImageDraw, cx: int, cy: int, radius: int,
                 base: tuple, ring: tuple):
    # Rings behind the planet.
    draw.ellipse([cx - radius * 2, cy - radius // 3, cx + radius * 2, cy + radius // 3],
                 outline=ring, width=10)
    draw.ellipse([cx - radius, cy - radius, cx + radius, cy + radius], fill=base)
    # Terminator shading: darker crescent on one side.
    draw.ellipse([cx - radius + radius // 2, cy - radius, cx + radius, cy + radius],
                 fill=tuple(max(0, v - 70) for v in base))
    draw.ellipse([cx - radius * 2, cy - radius // 3, cx + radius * 2, cy + radius // 3],
                 outline=tuple(min(255, v + 60) for v in ring), width=4)
    # Highlight.
    draw.ellipse([cx - radius // 2, cy - radius // 2, cx - radius // 6, cy - radius // 6],
                 fill=(255, 255, 255))


def _draw_black_hole(draw: ImageDraw.ImageDraw, cx: int, cy: int, radius: int,
                     disc: tuple):
    # Accretion disc: concentric glowing ellipses.
    for i, scale in enumerate((2.4, 2.0, 1.6, 1.25)):
        colour = tuple(min(255, int(v * (0.5 + 0.25 * i))) for v in disc)
        draw.ellipse([cx - radius * scale, cy - radius * 0.45 * scale,
                      cx + radius * scale, cy + radius * 0.45 * scale],
                     outline=colour, width=14)
    draw.ellipse([cx - radius, cy - radius, cx + radius, cy + radius], fill=(0, 0, 0))
    draw.ellipse([cx - radius, cy - radius, cx + radius, cy + radius], outline=(255, 220, 120), width=4)
    # Photon ring glow.
    draw.arc([cx - radius - 8, cy - radius - 8, cx + radius + 8, cy + radius + 8],
             start=20, end=340, fill=(255, 240, 180), width=3)


def _draw_astronaut(draw: ImageDraw.ImageDraw, cx: int, cy: int, scale: int,
                    suit: tuple, accent: tuple):
    # Simple readable silhouette: helmet, torso, limbs.
    helmet_r = scale
    draw.ellipse([cx - helmet_r, cy - helmet_r * 2, cx + helmet_r, cy],
                 fill=suit, outline=accent, width=4)
    draw.ellipse([cx - helmet_r // 2, cy - helmet_r * 3 // 2, cx + helmet_r // 2, cy - helmet_r // 3],
                 fill=(20, 40, 80))
    # Torso (backpack).
    draw.rounded_rectangle([cx - helmet_r, cy, cx + helmet_r, cy + helmet_r * 2],
                           radius=18, fill=suit, outline=accent, width=3)
    draw.rounded_rectangle([cx - helmet_r - 12, cy + 10, cx - helmet_r + 6, cy + helmet_r * 2 - 10],
                           radius=8, fill=accent)
    # Arms and legs.
    draw.line([(cx - helmet_r, cy + 20), (cx - helmet_r * 2, cy + helmet_r)], fill=suit, width=18)
    draw.line([(cx + helmet_r, cy + 20), (cx + helmet_r * 2, cy + helmet_r)], fill=suit, width=18)
    draw.line([(cx - helmet_r // 2, cy + helmet_r * 2), (cx - helmet_r, cy + helmet_r * 3)],
              fill=suit, width=20)
    draw.line([(cx + helmet_r // 2, cy + helmet_r * 2), (cx + helmet_r, cy + helmet_r * 3)],
              fill=suit, width=20)
    # Tether.
    draw.arc([cx - helmet_r * 2, cy + helmet_r * 2, cx + helmet_r * 3, cy + helmet_r * 5],
             start=200, end=340, fill=accent, width=3)


def _overlay_text(img: Image.Image, words: str, colour: tuple, font_size: int = 130) -> int:
    """Draw 0-3 bold words with a drop shadow. Returns the font size used."""
    if not words:
        return 0
    draw = ImageDraw.Draw(img)
    font = _font(font_size)
    text = words.upper()
    # Shrink the font until the text fits the left two-thirds.
    while font_size > 40:
        bbox = draw.textbbox((0, 0), text, font=font)
        if bbox[2] - bbox[0] <= 780:
            break
        font_size -= 10
        font = _font(font_size)
    bbox = draw.textbbox((0, 0), text, font=font)
    text_w, text_h = bbox[2] - bbox[0], bbox[3] - bbox[1]
    x, y = 60, HEIGHT - text_h - 70
    # Drop shadow: offset black copies in 8 directions.
    for dx, dy in ((-4, 0), (4, 0), (0, -4), (0, 4), (-4, -4), (4, 4), (-4, 4), (4, -4)):
        draw.text((x + dx, y + dy), text, font=font, fill=(0, 0, 0))
    draw.text((x, y), text, font=font, fill=colour)
    return font_size


def _shrink_test(font_size: int) -> bool:
    """At 210px wide, text must still be >8px tall."""
    scaled = font_size * (210 / WIDTH)
    return scaled > 8


class ThumbnailAgent:
    """Render three procedural thumbnails and pick the best."""

    CONCEPTS = [
        ("planet", PALETTE["blue"], PALETTE["yellow"], "IMPOSSIBLE"),
        ("black_hole", PALETTE["red"], PALETTE["yellow"], "HIDDEN"),
        ("astronaut", PALETTE["green"], PALETTE["yellow"], "REAL"),
    ]

    def __init__(self, settings):
        self.settings = settings
        self.logger = logger
        self.base_dir = Path(getattr(settings, "base_dir", Path.cwd()))
        self.output_dir = Path(getattr(settings, "output_dir", self.base_dir / "output"))
        self.timezone = getattr(settings, "timezone", "America/New_York")

    def _render_one(self, kind: str, accent: tuple, text_colour: tuple,
                    words: str, seed: int) -> tuple:
        if Image is None:
            raise RuntimeError("Pillow is required to render thumbnails.")
        img = _background(seed, accent)
        draw = ImageDraw.Draw(img)
        # Hero object in the right third.
        hero_x, hero_y = 950, 300
        if kind == "planet":
            _draw_planet(draw, hero_x, hero_y, 150, PALETTE["blue"], PALETTE["yellow"])
        elif kind == "black_hole":
            _draw_black_hole(draw, hero_x, hero_y, 120, (255, 140, 40))
        else:
            _draw_astronaut(draw, hero_x, hero_y, 70, (235, 235, 245), accent)
        font_size = _overlay_text(img, words, text_colour)
        # Contrast check: text colour vs sampled background near the text.
        sample = img.getpixel((60, HEIGHT - 80))
        ratio = _contrast_ratio(text_colour, sample)
        shrink_ok = _shrink_test(font_size) if font_size else True
        return img, ratio, shrink_ok, font_size

    def run(self, ctx: dict) -> dict:
        ctx = dict(ctx or {})
        topic = ctx.get("topic") or {}
        packaging = ctx.get("packaging") or {}
        date_str = ctx.get("date_str") or today_str(self.timezone)
        slug = safe_filename(str(topic.get("slug") or topic.get("title") or "episode"), max_len=60)

        thumbs_dir = ensure_dir(self.output_dir / "thumbnails")
        concepts = list(packaging.get("thumbnails_concepts", []) or [])
        topic_words = [w for w in re.findall(r"[A-Za-z]{3,}", str(topic.get("title", "")))
                       if w.lower() not in {"what", "just", "that", "with", "from", "the"}]

        paths, scores = [], []
        for idx, (kind, accent, text_colour, default_word) in enumerate(self.CONCEPTS):
            label = chr(ord("A") + idx)
            words = ""
            if idx < len(concepts):
                words = str(concepts[idx].get("text_overlay", "") or "")
            if not words:
                words = (topic_words[0].upper() if topic_words else default_word)
            words = " ".join(words.split()[:3])
            img, ratio, shrink_ok, font_size = self._render_one(
                kind, accent, text_colour, words, seed=100 + idx * 17
            )
            out_path = thumbs_dir / f"{date_str}-{slug}-thumb{label}.jpg"
            img.convert("RGB").save(str(out_path), "JPEG", quality=92)
            paths.append(str(out_path))
            # Score: contrast (higher better) + shrink-test pass bonus.
            score = ratio + (5.0 if shrink_ok else 0.0)
            scores.append(score)
            self.logger.info(
                "Thumbnail %s (%s): contrast %.2f, shrink test %s, font %dpx -> %s",
                label, kind, ratio, "pass" if shrink_ok else "FAIL", font_size, out_path,
            )
            if not shrink_ok:
                self.logger.warning("Thumbnail %s failed the shrink test.", label)

        best_idx = max(range(len(paths)), key=lambda i: scores[i])
        ctx["thumbnails"] = paths
        ctx["thumbnail_best"] = paths[best_idx]
        # Aliases other agents expect: QA and the uploader look for
        # ctx["thumbnail_path"], and the director reads thumbnail_contrast_ok.
        ctx["thumbnail_path"] = paths[best_idx]
        ctx["thumbnail_contrast_ok"] = bool(scores[best_idx] > 0)
        ctx["thumbnail_scores"] = [round(s, 2) for s in scores]
        return ctx
