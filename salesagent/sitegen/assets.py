"""Photos: download Instagram media, measure them, write web-sized copies.

Measurements here are plain image statistics (size, sharpness, exposure). The AI
review in content.py can refine quality, kind and alt text later; without it these
numbers decide on their own.
"""

from __future__ import annotations

import colorsys
import io
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import httpx
from PIL import Image as PILImage
from PIL import ImageFilter, ImageOps, ImageStat

from salesagent.sitegen.render import SRCSET_WIDTHS
from salesagent.sitegen.spec import Image

MAX_BYTES = 12_000_000
MAX_PHOTOS = 24
DUPLICATE_BITS = 6  # hashes this close are the same photo (reposts, carousel copies)
TEXT_AREA_MAX = 0.02  # share of a photo covered by text: flyers and post graphics measured 2-14%, work photos 0-1%
_ocr = None


@dataclass
class Photo:
    id: str
    url: str
    caption: str = ""
    permalink: str = ""
    is_video: bool = False
    likes: int = 0
    data: bytes = b""
    w: int = 0
    h: int = 0
    sharpness: float = 0.0
    brightness: float = 0.0
    quality: float = 0.0
    hash: int = 0
    # filled by the AI review when it runs
    kind: str = "work"
    alt: str = ""
    focal: tuple[float, float] = (0.5, 0.5)
    rejected: bool = False
    notes: list[str] = field(default_factory=list)


def photos_from_media(media: list[dict]) -> list[Photo]:
    """Instagram media list -> candidate photos (newest first, as the API returns them)."""
    out = []
    for m in media:
        video = m.get("media_type") == "VIDEO"
        url = m.get("thumbnail_url") if video else m.get("media_url")
        if url:
            out.append(Photo(id=str(m.get("id")), url=url, caption=m.get("caption") or "",
                             permalink=m.get("permalink") or "", is_video=video, likes=int(m.get("like_count") or 0)))
    return out


def download(http: httpx.Client, photo: Photo) -> bool:
    try:
        with http.stream("GET", photo.url) as r:
            if r.status_code != 200:
                photo.notes.append(f"http {r.status_code}")
                return False
            buf = bytearray()
            for chunk in r.iter_bytes():
                buf += chunk
                if len(buf) > MAX_BYTES:
                    photo.notes.append("too large")
                    return False
        photo.data = bytes(buf)
        return True
    except httpx.HTTPError as e:
        photo.notes.append(type(e).__name__)
        return False


def _open(data: bytes) -> PILImage.Image:
    img = PILImage.open(io.BytesIO(data))
    return ImageOps.exif_transpose(img).convert("RGB")


def _ahash(img: PILImage.Image) -> int:
    small = img.convert("L").resize((8, 8), PILImage.Resampling.LANCZOS)
    px = list(small.tobytes())
    avg = sum(px) / 64
    return sum(1 << i for i, p in enumerate(px) if p > avg)


def measure(photo: Photo) -> None:
    img = _open(photo.data)
    photo.w, photo.h = img.size
    gray = img.convert("L")
    gray.thumbnail((512, 512))
    photo.brightness = ImageStat.Stat(gray).mean[0]
    photo.sharpness = ImageStat.Stat(gray.filter(ImageFilter.FIND_EDGES)).var[0]
    photo.hash = _ahash(img)
    res = min(min(photo.w, photo.h) / 1080, 1.0)
    sharp = min(photo.sharpness / 600, 1.0)
    exposure = 1.0 if 45 <= photo.brightness <= 225 else 0.6
    q = (0.45 * res + 0.55 * sharp) * exposure
    photo.quality = round(min(q, 0.6) if photo.is_video else q, 3)  # video stills are soft


def drop_duplicates(photos: list[Photo]) -> list[Photo]:
    kept: list[Photo] = []
    for p in sorted(photos, key=lambda p: -p.quality):
        if all(bin(p.hash ^ k.hash).count("1") > DUPLICATE_BITS for k in kept):
            kept.append(p)
    return kept


def text_area(photo: Photo) -> Optional[float]:
    """Share of the photo covered by text (free local OCR), or None when the `ocr` extra is not installed."""
    global _ocr
    try:
        from rapidocr_onnxruntime import RapidOCR
    except ImportError:
        return None
    if _ocr is None:
        _ocr = RapidOCR()
    img = _open(photo.data)
    img.thumbnail((600, 600))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=85)
    boxes, _ = _ocr(buf.getvalue())
    covered = sum((max(x for x, _ in b) - min(x for x, _ in b)) * (max(y for _, y in b) - min(y for _, y in b))
                  for b, _text, _score in boxes or [])
    return covered / (img.width * img.height)


def thumbnail_jpeg(photo: Photo, side: int = 400) -> bytes:
    img = _open(photo.data)
    img.thumbnail((side, side))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=70)
    return buf.getvalue()


def write_variants(photo: Photo, site_dir: Path) -> Image:
    """Save web copies under <site>/img and return the spec Image pointing at them."""
    img = _open(photo.data)
    (site_dir / "img").mkdir(parents=True, exist_ok=True)
    widths = [w for w in SRCSET_WIDTHS if w < photo.w] + [photo.w]  # same sizes srcset() asks for
    for w in widths:
        out = site_dir / "img" / f"{photo.id}-{w}.webp"
        if not out.exists():
            copy = img if w == photo.w else img.resize((w, round(photo.h * w / photo.w)), PILImage.Resampling.LANCZOS)
            copy.save(out, "WEBP", quality=80, method=5)
    return Image(
        id=photo.id,
        src=f"img/{photo.id}-{widths[min(len(widths) - 1, 1)]}.webp",
        src_template=f"img/{photo.id}-{{w}}.webp",
        w=photo.w,
        h=photo.h,
        alt=photo.alt,
        focal=photo.focal,
        quality=photo.quality,
        kind=photo.kind,  # type: ignore[arg-type]
        source=photo.permalink or "instagram",
    )


def write_og_image(photo: Photo, site_dir: Path, name: str = "og.jpg") -> str:
    """1200x630 crop around the focal point: the picture Instagram shows with the link."""
    img = _open(photo.data)
    w, h = img.size
    cw, ch = (w, round(w / 1.905)) if w / h < 1.905 else (round(h * 1.905), h)
    fx, fy = photo.focal
    left = min(max(round(fx * w - cw / 2), 0), w - cw)
    top = min(max(round(fy * h - ch / 2), 0), h - ch)
    img.crop((left, top, left + cw, top + ch)).resize((1200, 630), PILImage.Resampling.LANCZOS).save(
        site_dir / name, "JPEG", quality=85)
    return name


def accent_from(data: bytes) -> str:
    """Brand colour from a logo or profile picture: the most common clearly coloured pixel group.

    Returns "" for black/white/grey logos, so the theme palette keeps its own accent.
    """
    img = _open(data)
    img.thumbnail((96, 96))
    best: Optional[tuple[int, tuple[int, int, int]]] = None
    for count, (r, g, b) in img.quantize(colors=8).convert("RGB").getcolors(96 * 96) or []:
        h, l, s = colorsys.rgb_to_hls(r / 255, g / 255, b / 255)
        if s < 0.35 or not 0.18 < l < 0.82:
            continue
        if best is None or count > best[0]:
            best = (count, (r, g, b))
    if not best or best[0] < 96 * 96 * 0.04:  # ignore specks
        return ""
    return "#" + "".join(f"{c:02X}" for c in best[1])
