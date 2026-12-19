from __future__ import annotations

from io import BytesIO

from PIL import Image
import pytest

from albedo_novels_core.domain.cover import InvalidImageError
from albedo_novels_infrastructure.images.pillow_codec import PillowImageCodec


FORMATS = {"image/jpeg": "JPEG", "image/png": "PNG", "image/webp": "WEBP"}


def _image(media_type: str, size: tuple[int, int] = (300, 450), mode: str = "RGB", **options: object) -> bytes:
    output = BytesIO()
    Image.new(mode, size, "red").save(output, format=FORMATS[media_type], **options)
    return output.getvalue()


def _exif(orientation: int | None = None) -> Image.Exif:
    exif = Image.Exif()
    exif[0x010F] = "Camera Maker"  # Make
    exif[0x8825] = {2: (51.0, 30.0, 0.0)}  # GPS latitude
    if orientation is not None:
        exif[0x0112] = orientation
    return exif


@pytest.mark.parametrize("media_type", list(FORMATS))
def test_reads_dimensions_and_reencodes_in_the_same_format_without_metadata(media_type: str) -> None:
    codec = PillowImageCodec()
    data = _image(media_type, exif=_exif())

    assert codec.dimensions(data, media_type) == (300, 450)
    clean = codec.reencode(data, media_type)

    with Image.open(BytesIO(clean)) as image:
        assert image.format == FORMATS[media_type]
        assert image.size == (300, 450)
        assert not image.getexif()
        assert "exif" not in image.info
    assert b"Camera Maker" not in clean


def test_png_text_chunks_are_dropped_and_transparency_is_kept() -> None:
    from PIL.PngImagePlugin import PngInfo

    info = PngInfo()
    info.add_text("Author", "Private Person")
    data = _image("image/png", mode="RGBA", pnginfo=info)

    clean = PillowImageCodec().reencode(data, "image/png")

    assert b"Private Person" not in clean
    with Image.open(BytesIO(clean)) as image:
        assert image.mode == "RGBA"


def test_exif_orientation_is_applied_to_the_pixels() -> None:
    data = _image("image/jpeg", size=(300, 450), exif=_exif(orientation=6))

    clean = PillowImageCodec().reencode(data, "image/jpeg")

    with Image.open(BytesIO(clean)) as image:
        assert image.size == (450, 300)


def test_only_the_declared_format_decoder_is_used() -> None:
    codec = PillowImageCodec()
    png = _image("image/png")

    with pytest.raises(InvalidImageError):
        codec.dimensions(png, "image/jpeg")
    with pytest.raises(InvalidImageError):
        codec.reencode(png, "image/webp")


@pytest.mark.parametrize("data", [b"\x89PNG\r\n\x1a\n" + b"\x00" * 40, b"", b"not an image"])
def test_garbage_is_invalid(data: bytes) -> None:
    with pytest.raises(InvalidImageError) as error:
        PillowImageCodec().dimensions(data, "image/png")
    assert error.value.field == "body"


def test_truncated_pixel_data_is_invalid() -> None:
    data = _image("image/png", size=(400, 400))
    truncated = data[: len(data) // 2]
    codec = PillowImageCodec()

    with pytest.raises(InvalidImageError):
        codec.reencode(truncated, "image/png")
