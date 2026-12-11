# ============================================================
# WAYTERO — UPLOAD IMAGE OPTIMISATION
# File: app/modules/admin/services/media_optimization.py
# Doc Ref: Admin Settings → Media Upload; Frontend/admin-portal/src/utils/mediaLimits.ts
#
# Admins upload screenshots and phone photos: a 2 MB PNG cut-out for a
# 1 MB slot is normal, not an error. Before the per-slot byte cap is
# enforced, raster images are:
#
#   * downscaled to a sensible longest edge for their slot,
#   * re-encoded as WebP (alpha preserved) with a quality ladder,
#   * falling back to JPEG (flattened on white) when WebP cannot fit.
#
# Vector (SVG), animated and PDF uploads are passed through untouched —
# re-encoding them would destroy what makes them useful. If the image is
# already inside the budget and dimensions, nothing is changed.
# ============================================================

from __future__ import annotations

import io
from dataclasses import dataclass

from PIL import Image, ImageOps, UnidentifiedImageError

# Longest edge we bother keeping per frontend slot kind. Mirrors
# Frontend/admin-portal/src/utils/mediaLimits.ts.
MAX_DIMENSION_BY_ASSET: dict[str, int] = {
    "favicon": 512,
    "logo": 1600,
    "og_image": 2000,
    "photo": 2000,
    "general": 1600,
    "document": 0,  # never re-encode paperwork
}

RASTER_TYPES = {
    "image/png",
    "image/jpeg",
    "image/jpg",
    "image/webp",
    "image/bmp",
    "image/tiff",
    "image/avif",
    "image/heic",
    "image/heif",
}

WEBP_QUALITIES = (90, 85, 80, 75, 70, 65, 60, 55, 50, 45)
JPEG_QUALITIES = (88, 82, 76, 70, 64, 58, 52)

# Once a render fits, keep stepping down to this quality before stopping.
# Stopping at the first fit would leave a 1 MB slot holding a 1.02 MB file —
# technically valid, needlessly heavy, and slow on mobile data.
QUALITY_FLOOR = 72

_EXT_FOR_TYPE = {
    "image/webp": ".webp",
    "image/jpeg": ".jpg",
    "image/png": ".png",
}


@dataclass
class OptimizedImage:
    data: bytes
    content_type: str
    filename: str
    width: int
    height: int
    resized: bool
    converted: bool

    @property
    def changed(self) -> bool:
        return self.resized or self.converted


def _stem(filename: str) -> str:
    name = (filename or "upload").rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    return name.rsplit(".", 1)[0] or "upload"


def _flatten(im: Image.Image) -> Image.Image:
    """JPEG has no alpha channel — composite onto white."""
    if im.mode in ("RGBA", "LA") or "transparency" in im.info:
        rgba = im.convert("RGBA")
        canvas = Image.new("RGB", rgba.size, (255, 255, 255))
        canvas.paste(rgba, mask=rgba.split()[-1])
        return canvas
    return im.convert("RGB")


def _encode(im: Image.Image, fmt: str, quality: int) -> bytes:
    buf = io.BytesIO()
    if fmt == "WEBP":
        im.save(buf, format="WEBP", quality=quality, method=6)
    else:
        im.save(buf, format="JPEG", quality=quality, optimize=True, progressive=True)
    return buf.getvalue()


def _best_under(im: Image.Image, max_bytes: int) -> tuple[bytes, str] | None:
    """Best WebP/JPEG render that fits max_bytes, or None.

    Walks the quality ladder downwards while the render still fits, and only
    stops at QUALITY_FLOOR so the saved file is comfortably inside the budget
    instead of scraping the ceiling.
    """
    has_alpha = im.mode in ("RGBA", "LA") or "transparency" in im.info
    webp_src = im if has_alpha else im.convert("RGB")
    jpeg_src = _flatten(im)

    for fmt, src, qualities, mime in (
        ("WEBP", webp_src, WEBP_QUALITIES, "image/webp"),
        ("JPEG", jpeg_src, JPEG_QUALITIES, "image/jpeg"),
    ):
        best: bytes | None = None
        for q in qualities:
            data = _encode(src, fmt, q)
            if len(data) <= max_bytes:
                best = data
                if q <= QUALITY_FLOOR:
                    break
        if best is not None:
            return best, mime

    return None


def optimize_image(
    content: bytes,
    *,
    filename: str,
    content_type: str,
    max_bytes: int,
    asset_type: str = "general",
) -> OptimizedImage | None:
    """Downscale/re-encode a raster upload so it fits `max_bytes`.

    Returns None when the upload is already acceptable or not something we
    should touch (SVG, GIF, PDF, unreadable bytes). The caller keeps the
    original bytes in that case.
    """
    ct = (content_type or "").lower().split(";")[0].strip()
    name_lower = (filename or "").lower()
    if ct and ct not in RASTER_TYPES:
        return None
    if name_lower.endswith((".svg", ".gif", ".pdf", ".ico")):
        return None

    max_dim = MAX_DIMENSION_BY_ASSET.get(asset_type, 2000)
    try:
        im = Image.open(io.BytesIO(content))
        im.load()
    except (UnidentifiedImageError, OSError, ValueError):
        return None
    if getattr(im, "is_animated", False):
        return None

    im = ImageOps.exif_transpose(im)
    src_w, src_h = im.size
    if src_w < 1 or src_h < 1:
        return None

    longest = max(src_w, src_h)
    scale = min(1.0, max_dim / longest) if max_dim else 1.0
    needs_resize = scale < 0.999
    over_budget = len(content) > max_bytes

    # Already small enough in bytes and pixels: leave the file alone.
    if not needs_resize and not over_budget:
        return None

    resized = im
    if needs_resize:
        target = (max(1, round(src_w * scale)), max(1, round(src_h * scale)))
        resized = im.resize(target, Image.LANCZOS)

    # Shrink further (10% steps) only if the quality ladder cannot fit.
    attempt = resized
    encoded = _best_under(attempt, max_bytes)
    guard = 0
    while encoded is None and max(attempt.size) > 128 and guard < 8:
        attempt = attempt.resize(
            (
                max(1, round(attempt.size[0] * 0.9)),
                max(1, round(attempt.size[1] * 0.9)),
            ),
            Image.LANCZOS,
        )
        encoded = _best_under(attempt, max_bytes)
        guard += 1

    if encoded is None:
        # Give the caller the smallest we could make, even if still over —
        # the byte-cap check will produce the honest message.
        fallback = _best_under(resized, max_bytes)
        if fallback is None:
            return None
        data, mime = fallback
    else:
        data, mime = encoded

    # Never replace a smaller original with a bigger "optimised" file.
    if len(data) >= len(content) and not needs_resize:
        return None

    out_w, out_h = attempt.size
    return OptimizedImage(
        data=data,
        content_type=mime,
        filename=_stem(filename) + _EXT_FOR_TYPE.get(mime, ".webp"),
        width=out_w,
        height=out_h,
        resized=needs_resize or (out_w, out_h) != (src_w, src_h),
        converted=len(data) < len(content),
    )
