from __future__ import annotations

from io import BytesIO
import warnings

from PIL import Image

from albedo_novels_core.application.ports import ImageCodec
from albedo_novels_core.domain.cover import InvalidImageError


_FORMATS = {"image/jpeg": "JPEG", "image/png": "PNG", "image/webp": "WEBP"}
# Cheap, predictable encoder settings: no PNG ``optimize`` pass and a fast
# WebP method keep the worst case well under a second.
_SAVE_OPTIONS: dict[str, dict[str, object]] = {
    "JPEG": {"quality": 85},
    "PNG": {"compress_level": 6},
    "WEBP": {"quality": 85, "method": 1},
}
# Stored covers are downscaled so their longest side is at most this many pixels.
STORED_COVER_MAX_SIDE = 1600
# EXIF orientation value -> the transpose that makes the pixels upright.
_ORIENTATION = {
    2: Image.Transpose.FLIP_LEFT_RIGHT,
    3: Image.Transpose.ROTATE_180,
    4: Image.Transpose.FLIP_TOP_BOTTOM,
    5: Image.Transpose.TRANSPOSE,
    6: Image.Transpose.ROTATE_270,
    7: Image.Transpose.TRANSVERSE,
    8: Image.Transpose.ROTATE_90,
}
_EXIF_ORIENTATION_TAG = 0x0112


class PillowImageCodec(ImageCodec):
    """Decode with Pillow and re-encode in the same format.

    Re-encoding drops EXIF, XMP, comments and text chunks (the ICC colour
    profile is kept), applies the EXIF orientation to the pixels, keeps only
    the first frame of an animation, and downscales so the longest side is at
    most ``max_side``. Only the declared format's decoder is tried, so the
    bytes cannot be read as another format.

    Any error Pillow raises while reading or writing untrusted bytes (its
    decoders and EXIF parser raise ``OSError``, ``ValueError``,
    ``struct.error``, ``EOFError``, ``KeyError``, ``IndexError`` and more) is
    an invalid image. ``MemoryError`` is not: it propagates as a server error.
    """

    def __init__(self, max_side: int = STORED_COVER_MAX_SIDE) -> None:
        self._max_side = max_side

    def dimensions(self, data: bytes, media_type: str) -> tuple[int, int]:
        with _invalid_image_on_error(), self._open(data, media_type) as image:
            return image.size

    def reencode(self, data: bytes, media_type: str) -> bytes:
        image_format = _FORMATS[media_type]
        with _invalid_image_on_error():
            with self._open(data, media_type) as image:
                icc_profile = image.info.get("icc_profile")
                orientation = _orientation(image)
                # ``thumbnail`` decodes once, at reduced size where the format
                # allows it (JPEG DCT scaling), and resizes in place; a
                # reducing gap of 1 halves the frame cheaply before resampling.
                image.thumbnail((self._max_side, self._max_side), reducing_gap=1.0)
                clean = _target_mode(image, image_format)
            try:
                if orientation is not None:
                    upright = clean.transpose(orientation)
                    clean.close()
                    clean = upright
                options = dict(_SAVE_OPTIONS[image_format])
                if icc_profile:
                    options["icc_profile"] = icc_profile
                output = BytesIO()
                clean.save(output, format=image_format, **options)
            finally:
                clean.close()
        return output.getvalue()

    @staticmethod
    def _open(data: bytes, media_type: str) -> Image.Image:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            return Image.open(BytesIO(data), formats=[_FORMATS[media_type]])


class _invalid_image_on_error:
    """Map every exception from Pillow to ``InvalidImageError``, except ``MemoryError``."""

    def __enter__(self) -> None:
        return None

    def __exit__(self, error_type: type[BaseException] | None, error: BaseException | None, _: object) -> bool:
        if error is None or isinstance(error, (InvalidImageError, MemoryError)) or not isinstance(error, Exception):
            return False
        if isinstance(error, (Image.DecompressionBombError, Image.DecompressionBombWarning)):
            raise InvalidImageError("The image is too large to decode.") from error
        raise InvalidImageError() from error


def _orientation(image: Image.Image) -> Image.Transpose | None:
    """The transpose for the EXIF orientation; unreadable EXIF counts as upright."""
    try:
        value = image.getexif().get(_EXIF_ORIENTATION_TAG)
    except Exception:  # noqa: BLE001 - a corrupt EXIF block must not reject an otherwise valid image
        return None
    return _ORIENTATION.get(value) if isinstance(value, int) else None


def _target_mode(image: Image.Image, image_format: str) -> Image.Image:
    """A copy in a mode the format can write, without metadata; palette transparency becomes alpha."""
    has_alpha = image.mode in ("RGBA", "LA", "PA") or (image.mode == "P" and "transparency" in image.info)
    if image_format == "JPEG" or not has_alpha:
        mode = "L" if image.mode in ("1", "L") else "RGB"
    else:
        mode = "RGBA"
    # ``convert`` returns a new image even when the mode is unchanged, so the
    # source's metadata (``info``) never reaches the encoder.
    converted = image.convert(mode)
    converted.info = {}
    return converted
