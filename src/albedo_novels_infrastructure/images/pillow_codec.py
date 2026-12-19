from __future__ import annotations

from io import BytesIO
import warnings

from PIL import Image, ImageOps, UnidentifiedImageError

from albedo_novels_core.application.ports import ImageCodec
from albedo_novels_core.domain.cover import InvalidImageError


_FORMATS = {"image/jpeg": "JPEG", "image/png": "PNG", "image/webp": "WEBP"}
_SAVE_OPTIONS: dict[str, dict[str, object]] = {
    "JPEG": {"quality": 90, "optimize": True},
    "PNG": {"optimize": True},
    "WEBP": {"quality": 90, "method": 4},
}
_DECODE_ERRORS = (UnidentifiedImageError, OSError, SyntaxError, ValueError, Image.DecompressionBombError)


class PillowImageCodec(ImageCodec):
    """Decode with Pillow and re-encode in the same format.

    Re-encoding drops EXIF, XMP, comments and text chunks (the ICC colour
    profile is kept), applies the EXIF orientation to the pixels, and keeps
    only the first frame of an animation. Only the declared format's decoder
    is tried, so the bytes cannot be read as another format.
    """

    def dimensions(self, data: bytes, media_type: str) -> tuple[int, int]:
        with self._open(data, media_type) as image:
            return image.size

    def reencode(self, data: bytes, media_type: str) -> bytes:
        image_format = _FORMATS[media_type]
        with self._open(data, media_type) as image:
            try:
                image.load()
                icc_profile = image.info.get("icc_profile")
                clean = _target_mode(ImageOps.exif_transpose(image), image_format)
                clean.info = {}
                options = dict(_SAVE_OPTIONS[image_format])
                if icc_profile:
                    options["icc_profile"] = icc_profile
                output = BytesIO()
                clean.save(output, format=image_format, **options)
            except _DECODE_ERRORS as error:
                raise InvalidImageError() from error
        return output.getvalue()

    @staticmethod
    def _open(data: bytes, media_type: str) -> Image.Image:
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error", Image.DecompressionBombWarning)
                return Image.open(BytesIO(data), formats=[_FORMATS[media_type]])
        except (*_DECODE_ERRORS, Image.DecompressionBombWarning) as error:
            raise InvalidImageError() from error


def _target_mode(image: Image.Image, image_format: str) -> Image.Image:
    """A copy in a mode the format can write; palette transparency becomes an alpha channel."""
    has_alpha = image.mode in ("RGBA", "LA", "PA") or (image.mode == "P" and "transparency" in image.info)
    if image_format == "JPEG":
        return image.convert("L" if image.mode in ("1", "L") else "RGB")
    if has_alpha:
        return image.convert("RGBA")
    return image.convert("L" if image.mode in ("1", "L") else "RGB")
