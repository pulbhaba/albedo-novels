"""Cover image use cases and rules.

Each use case test runs on the in-memory adapters and on SQLite. The image
codec is a fake port here; the Pillow adapter has its own tests under
``tests/infrastructure/images``.
"""
from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
import hashlib
from typing import Any

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from albedo_novels_core.application import (
    ChapterMetadataUseCases,
    CoverUseCases,
    CreateNovelCommand,
    ForbiddenError,
    ModerationUseCases,
    NotFoundError,
    NovelUseCases,
    PortBackedNovelQueries,
    StaticGenreRepository,
    UpdateNovelCommand,
    ValidationError,
)
from albedo_novels_core.domain.cover import (
    MAX_COVER_BYTES,
    CoverTooLargeError,
    InvalidImageError,
    UnsupportedCoverTypeError,
    cover_from_file_name,
    parse_cover_media_type,
    sniff_media_type,
)
from albedo_novels_core.domain.metadata import DEFAULT_GENRES
from albedo_novels_core.domain.models import CoverImage, NovelId, UserContext, UserId
from albedo_novels_infrastructure.persistence.in_memory import (
    InMemoryChapterRepository,
    InMemoryContentStorage,
    InMemoryCoverImageStorage,
    InMemoryLibraryRepository,
    InMemoryNovelRepository,
)
from albedo_novels_infrastructure.persistence.sqlalchemy import (
    SqlAlchemyChapterRepository,
    SqlAlchemyGenreRepository,
    SqlAlchemyLibraryRepository,
    SqlAlchemyNovelQueries,
    SqlAlchemyNovelRepository,
    TransactionalSessions,
    initialize_database_schema,
)


AUTHOR = UserContext(UserId("author-1"), frozenset({"ROLE_EDITOR"}))
OTHER_AUTHOR = UserContext(UserId("author-2"), frozenset({"ROLE_EDITOR"}))
READER = UserContext(UserId("reader-1"), frozenset({"ROLE_USER"}))
ADMIN = UserContext(UserId("admin-1"), frozenset({"ROLE_ADMIN"}))

PNG = b"\x89PNG\r\n\x1a\n" + b"png pixels"
JPEG = b"\xff\xd8\xff\xe0" + b"jpeg pixels"
WEBP = b"RIFF\x10\x00\x00\x00WEBPVP8 " + b"webp pixels"


class FakeCodec:
    """Reports fixed dimensions and 're-encodes' by prefixing the bytes."""

    def __init__(self) -> None:
        self.size = (600, 900)
        self.reencoded: list[bytes] = []

    def dimensions(self, data: bytes, media_type: str) -> tuple[int, int]:
        if b"broken" in data:
            raise InvalidImageError()
        return self.size

    def reencode(self, data: bytes, media_type: str) -> bytes:
        self.reencoded.append(data)
        return b"clean:" + data


class _Ids:
    def __init__(self) -> None:
        self._next = 0

    def new_id(self) -> str:
        self._next += 1
        return f"id-{self._next:03d}"


class _Clock:
    def utcnow_iso(self) -> str:
        return "2026-12-20T00:00:00+00:00"


@dataclass
class World:
    novels: Any
    storage: InMemoryCoverImageStorage
    codec: FakeCodec
    covers: CoverUseCases
    novel_use_cases: NovelUseCases
    chapter_use_cases: ChapterMetadataUseCases
    moderation: ModerationUseCases

    def novel(self, published: bool = True, author: UserContext = AUTHOR) -> NovelId:
        novel = self.novel_use_cases.create_novel(author, CreateNovelCommand(title="Glass", author_id=author.user_id)).novel
        if published:
            chapter = self.chapter_use_cases.create_chapter(author, novel.id, "One", "Words")
            self.chapter_use_cases.publish_chapter(author, novel.id, chapter.chapter_id)
        return novel.id


def _world(novels, chapters, library, genres, queries, uow) -> World:  # noqa: ANN001
    storage = InMemoryCoverImageStorage()
    codec = FakeCodec()
    content = InMemoryContentStorage()
    clock = _Clock()
    resolved_queries = queries if queries is not None else PortBackedNovelQueries(novels, chapters, library)
    return World(
        novels=novels,
        storage=storage,
        codec=codec,
        covers=CoverUseCases(novels, storage, codec, queries=resolved_queries, uow=uow),
        novel_use_cases=NovelUseCases(
            novels, library, _Ids(), clock, chapters=chapters, queries=queries, genres=genres,
            content=content, uow=uow, covers=storage,
        ),
        chapter_use_cases=ChapterMetadataUseCases(novels, chapters, _Ids(), content=content, clock=clock, uow=uow),
        moderation=ModerationUseCases(novels, chapters, content, clock, queries=queries, genres=genres, library=library),
    )


@pytest.fixture(params=["memory", "sqlite"])
def world(request: pytest.FixtureRequest, tmp_path) -> Iterator[World]:  # noqa: ANN001
    if request.param == "memory":
        yield _world(
            InMemoryNovelRepository(), InMemoryChapterRepository(), InMemoryLibraryRepository(),
            StaticGenreRepository(DEFAULT_GENRES), None, None,
        )
        return
    url = f"sqlite:///{tmp_path / 'covers.db'}"
    initialize_database_schema(url)
    engine = create_engine(url)
    sessions = TransactionalSessions(sessionmaker(bind=engine, expire_on_commit=False))
    try:
        yield _world(
            SqlAlchemyNovelRepository(sessions), SqlAlchemyChapterRepository(sessions),
            SqlAlchemyLibraryRepository(sessions), SqlAlchemyGenreRepository(sessions),
            SqlAlchemyNovelQueries(sessions), sessions,
        )
    finally:
        engine.dispose()


def _expected(data: bytes, media_type: str) -> CoverImage:
    return CoverImage(hashlib.sha256(b"clean:" + data).hexdigest(), media_type)


# Rules.

@pytest.mark.parametrize(
    ("header", "media_type"),
    [("image/png", "image/png"), ("IMAGE/JPEG", "image/jpeg"), ("image/webp; q=1", "image/webp")],
)
def test_accepted_content_types(header: str, media_type: str) -> None:
    assert parse_cover_media_type(header) == media_type


@pytest.mark.parametrize("header", [None, "", "image/gif", "image/svg+xml", "application/octet-stream", "text/html"])
def test_other_content_types_are_unsupported(header: object) -> None:
    with pytest.raises(UnsupportedCoverTypeError) as error:
        parse_cover_media_type(header)
    assert error.value.field == "Content-Type"


def test_magic_bytes_identify_only_the_three_formats() -> None:
    assert [sniff_media_type(data) for data in (PNG, JPEG, WEBP)] == ["image/png", "image/jpeg", "image/webp"]
    assert sniff_media_type(b"GIF89a....") is None
    assert sniff_media_type(b"<svg xmlns=") is None
    assert sniff_media_type(b"RIFF\x00\x00\x00\x00WAVE") is None


def test_file_names_parse_only_a_sha256_and_a_known_extension() -> None:
    digest = "a" * 64
    assert cover_from_file_name(f"{digest}.png") == CoverImage(digest, "image/png")
    assert cover_from_file_name(f"{digest}.jpg") == CoverImage(digest, "image/jpeg")
    for name in (f"{digest}.gif", f"{digest}.PNG", f"{'A' * 64}.png", f"{digest[:-1]}.png", f"{digest}.png.png", "x.png"):
        assert cover_from_file_name(name) is None


# Upload.

def test_upload_reencodes_stores_by_hash_and_returns_the_manuscript(world: World) -> None:
    novel_id = world.novel(published=False)

    summary = world.covers.upload(AUTHOR, novel_id, "image/png", PNG)

    cover = _expected(PNG, "image/png")
    assert summary.novel.cover_image == cover
    assert world.codec.reencoded == [PNG]
    assert world.storage.get(novel_id, cover) == b"clean:" + PNG
    assert world.novels.get(novel_id).cover_image == cover


def test_upload_requires_the_editor_role_and_ownership(world: World) -> None:
    novel_id = world.novel()
    for user in (READER, ADMIN):
        with pytest.raises(ForbiddenError):
            world.covers.upload(user, novel_id, "image/png", PNG)
    for user, target in ((OTHER_AUTHOR, novel_id), (AUTHOR, NovelId("missing"))):
        with pytest.raises(NotFoundError):
            world.covers.upload(user, target, "image/png", PNG)
    # Ownership is checked before the body, so a stranger learns nothing from validation errors.
    with pytest.raises(NotFoundError):
        world.covers.upload(OTHER_AUTHOR, novel_id, "image/gif", b"")
    assert world.storage.file_names(novel_id) == []
    assert world.codec.reencoded == []


@pytest.mark.parametrize(
    ("content_type", "data", "error_type", "field"),
    [
        ("image/gif", b"GIF89a", UnsupportedCoverTypeError, "Content-Type"),
        (None, PNG, UnsupportedCoverTypeError, "Content-Type"),
        ("image/png", b"", ValidationError, "body"),
        ("image/png", PNG + b"\x00" * MAX_COVER_BYTES, CoverTooLargeError, "body"),
        # Spoofed: the header says one format, the bytes are another.
        ("image/jpeg", PNG, ValidationError, "body"),
        ("image/png", b"<svg onload=alert(1)>", ValidationError, "body"),
        ("image/webp", JPEG, ValidationError, "body"),
        ("image/png", PNG + b"broken", InvalidImageError, "body"),
    ],
)
def test_upload_rejections(world: World, content_type: str | None, data: bytes, error_type: type, field: str) -> None:
    novel_id = world.novel()

    with pytest.raises(error_type) as error:
        world.covers.upload(AUTHOR, novel_id, content_type, data)

    assert error.value.field == field
    assert world.storage.file_names(novel_id) == []
    assert world.novels.get(novel_id).cover_image is None


def test_upload_at_the_size_limit_is_accepted(world: World) -> None:
    novel_id = world.novel()
    data = PNG + b"\x00" * (MAX_COVER_BYTES - len(PNG))

    assert world.covers.upload(AUTHOR, novel_id, "image/png", data).novel.cover_image is not None


@pytest.mark.parametrize("size", [(199, 600), (600, 199), (4001, 600), (600, 4001), (0, 0)])
def test_upload_rejects_dimensions_out_of_bounds(world: World, size: tuple[int, int]) -> None:
    novel_id = world.novel()
    world.codec.size = size

    with pytest.raises(ValidationError) as error:
        world.covers.upload(AUTHOR, novel_id, "image/png", PNG)

    assert error.value.field == "body"
    assert world.codec.reencoded == []


@pytest.mark.parametrize("size", [(200, 200), (4000, 4000), (200, 4000), (4000, 200)])
def test_upload_accepts_dimensions_on_the_bounds_without_an_aspect_rule(world: World, size: tuple[int, int]) -> None:
    novel_id = world.novel()
    world.codec.size = size

    assert world.covers.upload(AUTHOR, novel_id, "image/png", PNG).novel.cover_image is not None


def test_replacing_a_cover_deletes_the_old_object_but_an_identical_upload_keeps_it(world: World) -> None:
    novel_id = world.novel()
    world.covers.upload(AUTHOR, novel_id, "image/png", PNG)
    world.covers.upload(AUTHOR, novel_id, "image/png", PNG)
    assert world.storage.file_names(novel_id) == [_expected(PNG, "image/png").file_name]

    world.covers.upload(AUTHOR, novel_id, "image/jpeg", JPEG)

    assert world.storage.file_names(novel_id) == [_expected(JPEG, "image/jpeg").file_name]
    assert world.novels.get(novel_id).cover_image == _expected(JPEG, "image/jpeg")


def test_metadata_edits_keep_the_uploaded_cover(world: World) -> None:
    novel_id = world.novel()
    world.covers.upload(AUTHOR, novel_id, "image/png", PNG)

    updated = world.novel_use_cases.update_manuscript(
        AUTHOR, novel_id, UpdateNovelCommand(title="Renamed", cover_url="https://covers.example/x.png", update_cover_url=True)
    )

    assert updated.novel.cover_image == _expected(PNG, "image/png")
    assert world.novels.get(novel_id).cover_image == _expected(PNG, "image/png")
    assert world.novels.get(novel_id).cover_url == "https://covers.example/x.png"


# Remove and delete.

def test_remove_clears_the_cover_and_deletes_the_object(world: World) -> None:
    novel_id = world.novel()
    world.covers.upload(AUTHOR, novel_id, "image/png", PNG)

    world.covers.remove(AUTHOR, novel_id)
    world.covers.remove(AUTHOR, novel_id)

    assert world.novels.get(novel_id).cover_image is None
    assert world.storage.file_names(novel_id) == []
    with pytest.raises(NotFoundError):
        world.covers.remove(OTHER_AUTHOR, novel_id)
    with pytest.raises(ForbiddenError):
        world.covers.remove(READER, novel_id)


def test_deleting_a_novel_deletes_its_covers(world: World) -> None:
    novel_id = world.novel()
    other_id = world.novel()
    world.covers.upload(AUTHOR, novel_id, "image/png", PNG)
    world.covers.upload(AUTHOR, other_id, "image/png", PNG)

    world.novel_use_cases.delete_manuscript(AUTHOR, novel_id)

    assert world.storage.file_names(novel_id) == []
    assert world.storage.file_names(other_id) == [_expected(PNG, "image/png").file_name]


# Reading.

def test_public_cover_is_served_only_while_the_novel_is_publicly_visible(world: World) -> None:
    visible = world.novel()
    draft = world.novel(published=False)
    for novel_id in (visible, draft):
        world.covers.upload(AUTHOR, novel_id, "image/png", PNG)
    name = _expected(PNG, "image/png").file_name

    served = world.covers.get_public(visible, name)
    assert (served.cover.media_type, served.data) == ("image/png", b"clean:" + PNG)

    with pytest.raises(NotFoundError):
        world.covers.get_public(draft, name)

    world.moderation.take_down(ADMIN, visible, "Spam")
    with pytest.raises(NotFoundError):
        world.covers.get_public(visible, name)
    world.moderation.restore(ADMIN, visible)
    assert world.covers.get_public(visible, name).data == b"clean:" + PNG


def test_public_cover_requires_the_current_file_name(world: World) -> None:
    novel_id = world.novel()
    world.covers.upload(AUTHOR, novel_id, "image/png", PNG)
    old_name = _expected(PNG, "image/png").file_name
    world.covers.upload(AUTHOR, novel_id, "image/jpeg", JPEG)

    for name in (old_name, _expected(JPEG, "image/png").file_name, "../secret", "x.jpg"):
        with pytest.raises(NotFoundError):
            world.covers.get_public(novel_id, name)
    with pytest.raises(NotFoundError):
        world.covers.get_public(NovelId("missing"), old_name)
    assert world.covers.get_public(novel_id, _expected(JPEG, "image/jpeg").file_name).cover.media_type == "image/jpeg"


def test_public_cover_of_a_novel_without_a_cover_is_not_found(world: World) -> None:
    novel_id = world.novel()

    with pytest.raises(NotFoundError):
        world.covers.get_public(novel_id, _expected(PNG, "image/png").file_name)


def test_authors_preview_their_own_cover_before_publication(world: World) -> None:
    novel_id = world.novel(published=False)
    with pytest.raises(NotFoundError):
        world.covers.get_own(AUTHOR, novel_id)

    world.covers.upload(AUTHOR, novel_id, "image/webp", WEBP)

    preview = world.covers.get_own(AUTHOR, novel_id)
    assert (preview.cover, preview.data) == (_expected(WEBP, "image/webp"), b"clean:" + WEBP)
    with pytest.raises(NotFoundError):
        world.covers.get_own(OTHER_AUTHOR, novel_id)
    with pytest.raises(ForbiddenError):
        world.covers.get_own(READER, novel_id)
