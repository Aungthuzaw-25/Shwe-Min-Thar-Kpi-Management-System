"""Evidence image compression (task evidence uploads).

Mirrors the avatar/logo pattern (``normalize_avatar_image`` in
``app.modules.auth.profile_router`` and ``normalize_logo_image`` in
``app.modules.system.branding``): a real image is decoded, EXIF-oriented,
downscaled to fit, and re-encoded as WebP — which strips EXIF metadata
and any payload hidden in it.

Only NEW uploads are compressed; files already stored are never
re-encoded (evidence must not change under users).
"""
from io import BytesIO

from PIL import Image, ImageOps

# Input formats the evidence allowlist admits (JPEG/PNG only — WebP is
# not an allowed evidence extension, so no WEBP input reaches here).
EVIDENCE_IMAGE_FORMATS = {"JPEG", "PNG"}
# Output: WebP at the avatar quality; method 6 is the slowest/highest
# quality preset, same as avatars and logos.
EVIDENCE_IMAGE_QUALITY = 85
EVIDENCE_IMAGE_MEDIA_TYPE = "image/webp"
# Longest side of the stored image. 1920px is full-HD width: a screenshot
# taken at 1920px or wider keeps its text readable at 1:1, and anything
# smaller is never upscaled (thumbnail only shrinks).
EVIDENCE_IMAGE_MAX_SIDE = 1920
# Decode safety budget: same pixel budget as avatars/logos (4096x4096).
# The per-side cap is wider (8192) because evidence screenshots can be
# long scrolling captures; the pixel budget is what bounds decode memory.
EVIDENCE_IMAGE_MAX_DIMENSION = 8192
EVIDENCE_IMAGE_MAX_PIXELS = 4096 * 4096
# MIME types that get compressed (the router already validated these
# against the evidence allowlist before calling here).
EVIDENCE_IMAGE_MIME_TYPES = {"image/jpeg", "image/png"}


def normalize_evidence_image(content: bytes) -> bytes:
    """Validate a real image and re-encode it as WebP, capped at 1920px
    on the longest side.

    Raises ValueError on invalid or oversized input, exactly like the
    avatar/logo normalizers (the caller maps it to 400).
    """
    if not content:
        raise ValueError("Invalid image data.")

    try:
        with Image.open(BytesIO(content)) as image:
            if image.format not in EVIDENCE_IMAGE_FORMATS:
                raise ValueError("Unsupported evidence image format.")
            if (
                image.width > EVIDENCE_IMAGE_MAX_DIMENSION
                or image.height > EVIDENCE_IMAGE_MAX_DIMENSION
                or image.width * image.height > EVIDENCE_IMAGE_MAX_PIXELS
            ):
                raise ValueError("Evidence image dimensions are too large.")
            image.verify()
        with Image.open(BytesIO(content)) as image:
            image = ImageOps.exif_transpose(image)
            mode = (
                "RGBA"
                if "transparency" in image.info or image.mode in {"RGBA", "LA", "PA"}
                else "RGB"
            )
            image = image.convert(mode)
            image.thumbnail(
                (EVIDENCE_IMAGE_MAX_SIDE, EVIDENCE_IMAGE_MAX_SIDE),
                Image.Resampling.LANCZOS,
            )
            output = BytesIO()
            image.save(output, format="WEBP", quality=EVIDENCE_IMAGE_QUALITY, method=6)
            return output.getvalue()
    except (
        OSError,
        Image.DecompressionBombError,
        SyntaxError,
        EOFError,
    ) as exc:
        raise ValueError("Invalid image data.") from exc
