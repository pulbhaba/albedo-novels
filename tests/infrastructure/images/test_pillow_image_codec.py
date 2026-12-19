from __future__ import annotations

from io import BytesIO
import random
import struct

from PIL import Image, ImageOps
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


def _corrupt_exif_jpeg() -> bytes:
    """A small JPEG whose EXIF ``Make`` entry is retagged as ``ImageWidth``: a text value where a number belongs."""
    exif = Image.Exif()
    exif[0x010F] = "Maker"
    exif[0x0112] = 6
    data = bytearray(_image("image/jpeg", size=(300, 300), exif=exif))
    tiff = data.index(b"Exif\x00\x00") + 6
    assert data[tiff + 10 : tiff + 14] == bytes.fromhex("010f0002")  # first entry: Make (0x010F), type ASCII
    data[tiff + 11] = 0x00  # tag 0x0100, ImageWidth
    return bytes(data)


@pytest.mark.filterwarnings("ignore:Corrupt EXIF data:UserWarning")
def test_corrupt_exif_is_ignored_instead_of_failing() -> None:
    data = _corrupt_exif_jpeg()
    # The trigger: rewriting this EXIF block fails inside Pillow.
    with Image.open(BytesIO(data)) as image, pytest.raises(struct.error):
        ImageOps.exif_transpose(image)
    codec = PillowImageCodec()

    clean = codec.reencode(data, "image/jpeg")

    with Image.open(BytesIO(clean)) as image:
        assert (image.format, image.size) == ("JPEG", (300, 300))
        assert not image.getexif()


@pytest.mark.filterwarnings("ignore::UserWarning")
@pytest.mark.parametrize("media_type", list(FORMATS))
def test_mutated_images_are_either_accepted_or_invalid_never_another_error(media_type: str) -> None:
    exif = Image.Exif()
    exif[0x010F] = "Maker"
    exif[0x0112] = 3
    original = _image(media_type, size=(240, 240), exif=exif)
    codec = PillowImageCodec()
    generator = random.Random(83)
    for _ in range(150):
        data = bytearray(original)
        for _ in range(generator.randint(1, 4)):
            data[generator.randrange(len(data))] = generator.randrange(256)
        try:
            codec.dimensions(bytes(data), media_type)
            codec.reencode(bytes(data), media_type)
        except InvalidImageError:
            pass


def test_large_covers_are_downscaled_to_the_stored_size() -> None:
    codec = PillowImageCodec()
    for media_type in FORMATS:
        clean = codec.reencode(_image(media_type, size=(2400, 3600)), media_type)
        with Image.open(BytesIO(clean)) as image:
            assert image.size == (1067, 1600)
    small = codec.reencode(_image("image/png", size=(300, 450)), "image/png")
    with Image.open(BytesIO(small)) as image:
        assert image.size == (300, 450)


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
