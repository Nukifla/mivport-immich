"""Makes the two JPEGs mivport takes from a photo (mivport README, "Photos").

view   long edge at most 1600 px, at most 2 MB
thumb  view scaled to a long edge of 320 px, at most 200 KB
Both upright, in sRGB and without any metadata.
"""

import io

import pillow_heif
from PIL import Image, ImageCms, ImageOps

pillow_heif.register_heif_opener()

VIEW, VIEW_MAX = 1600, 2 << 20
THUMB, THUMB_MAX = 320, 200 << 10


class ImageError(Exception):
    pass


def scaled(w: int, h: int, edge: int) -> tuple[int, int]:
    """w x h with the long edge at most edge; the server's own rounding."""
    long = max(w, h)
    if long <= edge:
        return w, h
    return max(1, (w * edge + long // 2) // long), max(1, (h * edge + long // 2) // long)


def long_edge(data: bytes) -> int:
    try:
        with Image.open(io.BytesIO(data)) as im:
            return max(im.size)
    except (OSError, ValueError, Image.DecompressionBombError) as e:
        raise ImageError(f"cannot read the picture: {e}") from e


def prepare(data: bytes) -> tuple[bytes, bytes]:
    try:
        with Image.open(io.BytesIO(data)) as im:
            im = ImageOps.exif_transpose(im)
            im = to_srgb(im)
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as e:
        raise ImageError(f"cannot read the picture: {e}") from e
    view = im.resize(scaled(*im.size, VIEW), Image.Resampling.LANCZOS)
    thumb = view.resize(scaled(*view.size, THUMB), Image.Resampling.LANCZOS)
    return encode(view, VIEW_MAX), encode(thumb, THUMB_MAX)


def to_srgb(im: Image.Image) -> Image.Image:
    profile = im.info.get("icc_profile")
    if im.has_transparency_data:
        im = im.convert("RGBA")
        white = Image.new("RGBA", im.size, "white")
        white.alpha_composite(im)
        im = white.convert("RGB")
    if profile and im.mode in ("RGB", "CMYK", "L"):
        try:
            source = ImageCms.ImageCmsProfile(io.BytesIO(profile))
            im = ImageCms.profileToProfile(im, source, ImageCms.createProfile("sRGB"), outputMode="RGB")
        except ImageCms.PyCMSError:
            pass  # a broken profile: take the colours as they are
    im = im.convert("RGB")
    im.info = {}  # or the encoder would copy metadata along
    return im


def encode(im: Image.Image, most: int) -> bytes:
    for quality in (82, 72, 60, 45):
        out = io.BytesIO()
        im.save(out, "JPEG", quality=quality, optimize=True, progressive=True)
        if out.tell() <= most:
            return out.getvalue()
    raise ImageError("the picture stays too large")
