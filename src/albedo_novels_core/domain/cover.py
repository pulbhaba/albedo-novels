"""Rules for uploaded cover images.

Pure functions: the declared media type, the size limit, the format read
from the leading magic bytes, the dimension bounds, and the public file
name. Decoding and re-encoding pixels happen behind the ``ImageCodec`` port.
"""
from __future__ import annotations

import re

from albedo_novels_core.domain.metadata import ValidationError
from albedo_novels_core.domain.models import COVER_IMAGE_EXTENSIONS, CoverImage


MAX_COVER_BYTES = 2 * 1024 * 1024
MIN_COVER_SIDE = 200
MAX_COVER_SIDE = 4000
# Bounds decode memory independently of the side limit (4000x4000 is the largest allowed).
MAX_COVER_PIXELS = 16_000_000
COVER_MEDIA_TYPES: tuple[str, ...] = tuple(COVER_IMAGE_EXTENSIONS)
CONTENT_TYPE_FIELD = "Content-Type"

_FILE_NAME = re.compile(r"(?P<hash>[0-9a-f]{64})\.(?P<extension>[a-z]+)")


class UnsupportedCoverTypeError(ValidationError):
    """The declared ``Content-Type`` is not an accepted cover format (HTTP 415)."""


class CoverTooLargeError(ValidationError):
    """The upload is larger than :data:`MAX_COVER_BYTES` (HTTP 413)."""


class InvalidImageError(ValidationError):
    """The bytes do not decode as an image of the declared format (HTTP 400)."""

    def __init__(self, message: str = "The image could not be decoded.") -> None:
        super().__init__("body", message)


def parse_cover_media_type(content_type: object) -> str:
    """Return the accepted media type named by a ``Content-Type`` header value."""
    value = content_type.split(";", 1)[0].strip().lower() if isinstance(content_type, str) else ""
    if value not in COVER_IMAGE_EXTENSIONS:
        raise UnsupportedCoverTypeError(
            CONTENT_TYPE_FIELD, f"Content-Type must be one of: {', '.join(COVER_MEDIA_TYPES)}."
        )
    return value


def require_cover_size(data: bytes) -> None:
    if not data:
        raise ValidationError("body", "The request body must contain the image.")
    if len(data) > MAX_COVER_BYTES:
        raise CoverTooLargeError("body", f"The image must be {MAX_COVER_BYTES} bytes or smaller.")


def sniff_media_type(data: bytes) -> str | None:
    """Identify JPEG, PNG, or WebP from the leading bytes; ``None`` for anything else."""
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def require_matching_format(data: bytes, media_type: str) -> None:
    """The declared type must match the bytes, so a spoofed header is rejected."""
    if sniff_media_type(data) != media_type:
        raise ValidationError("body", f"The image content is not {media_type}.")


def require_cover_dimensions(width: int, height: int) -> None:
    if not (
        MIN_COVER_SIDE <= width <= MAX_COVER_SIDE
        and MIN_COVER_SIDE <= height <= MAX_COVER_SIDE
        and width * height <= MAX_COVER_PIXELS
    ):
        raise ValidationError(
            "body",
            f"The image must be between {MIN_COVER_SIDE}x{MIN_COVER_SIDE} and "
            f"{MAX_COVER_SIDE}x{MAX_COVER_SIDE} pixels; it is {width}x{height}.",
        )


def cover_from_file_name(file_name: str) -> CoverImage | None:
    """Parse ``<sha256>.<extension>`` from a public cover URL; ``None`` when malformed."""
    match = _FILE_NAME.fullmatch(file_name)
    if match is None:
        return None
    media_type = next(
        (media for media, extension in COVER_IMAGE_EXTENSIONS.items() if extension == match["extension"]),
        None,
    )
    return CoverImage(match["hash"], media_type) if media_type is not None else None
