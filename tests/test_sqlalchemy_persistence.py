from __future__ import annotations

import dataclasses

import pytest
from sqlalchemy import create_engine, inspect
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from albedo_novels_core.application import DuplicateIsbnError
from albedo_novels_core.domain.models import Chapter, ChapterId, ChapterStatus, LibraryEntry, Novel, NovelId, NovelStatus, UserId
from albedo_novels_infrastructure.persistence.sqlalchemy import (
    Base,
    ChapterRow,
    LibraryEntryRow,
    NovelRow,
    SqlAlchemyChapterRepository,
    SqlAlchemyLibraryRepository,
    SqlAlchemyNovelRepository,
)


def _repositories() -> tuple[SqlAlchemyNovelRepository, SqlAlchemyLibraryRepository, SqlAlchemyChapterRepository]:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine, expire_on_commit=False)
    return SqlAlchemyNovelRepository(sessions), SqlAlchemyLibraryRepository(sessions), SqlAlchemyChapterRepository(sessions)


def test_schema_creates_only_the_service_owned_tables() -> None:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)

    assert set(inspect(engine).get_table_names()) == {
        "novels", "library_entries", "chapters", "genres", "novel_genres", "novel_tags", "reading_progress",
    }
    assert {column["name"] for column in inspect(engine).get_columns("novels")} == {
        "id", "title", "author_id", "status", "created_at", "updated_at", "isbn", "last_modified_user_id",
        "synopsis", "cover_url", "completion_status", "author_name",
        "moderation_state", "moderation_reason", "moderated_by", "moderated_at",
        "cover_image_hash", "cover_image_type",
    }
    assert {column["name"] for column in inspect(engine).get_columns("library_entries")} == {
        "user_id", "novel_id", "created_at",
    }
    assert {column["name"] for column in inspect(engine).get_columns("chapters")} == {
        "id", "novel_id", "title", "display_order", "status", "published_at", "created_at", "updated_at",
        "last_published_at", "word_count", "published_version", "latest_version", "published_word_count",
    }
    assert NovelRow.__table__.c.status.nullable is False
    assert LibraryEntryRow.__table__.c.novel_id.foreign_keys
    assert ChapterRow.__table__.c.novel_id.foreign_keys
    assert ChapterRow.__table__.c.status.nullable is False


def test_sqlalchemy_novel_repository_round_trips_metadata_only() -> None:
    novels, _, _ = _repositories()
    novel = Novel(
        id=NovelId("novel-1"),
        title="The Title",
        author_id=UserId("author-1"),
        status=NovelStatus.DRAFT,
        created_at="2026-08-01T00:00:00+00:00",
        updated_at="2026-08-01T00:00:00+00:00",
        isbn="978000000001",
    )

    assert novels.save(novel) == novel
    assert novels.get(NovelId("novel-1")) == novel
    assert novels.list_by_author(UserId("author-1")) == [novel]
    assert novels.count_all() == 1

    updated = Novel(
        id=novel.id, title="Updated title", author_id=novel.author_id,
        status=novel.status, created_at=novel.created_at,
        updated_at="2026-08-02T00:00:00+00:00", isbn=novel.isbn,
    )
    assert novels.save(updated) == updated
    assert novels.get(novel.id) == updated


def test_sqlalchemy_library_repository_is_idempotent() -> None:
    novels, library, _ = _repositories()
    novels.save(
        Novel(
            id=NovelId("novel-1"), title="Title", author_id=UserId("author-1"),
            status=NovelStatus.PUBLISHED, created_at="2026-08-01", updated_at="2026-08-01",
        )
    )
    entry = LibraryEntry(UserId("reader-1"), NovelId("novel-1"), "2026-08-02")

    assert library.save(entry) == entry
    assert library.save(entry) == entry
    assert library.list_by_user(UserId("reader-1")) == [entry]

    library.delete(UserId("reader-1"), NovelId("novel-1"))
    assert library.list_by_user(UserId("reader-1")) == []


def test_sqlalchemy_chapter_repository_round_trips_metadata_in_display_order() -> None:
    novels, _, chapters = _repositories()
    novels.save(
        Novel(
            id=NovelId("novel-1"), title="Title", author_id=UserId("author-1"),
            status=NovelStatus.DRAFT, created_at="2026-08-01", updated_at="2026-08-01",
        )
    )
    later = Chapter(NovelId("novel-1"), ChapterId("chapter-2"), "Later", 2, ChapterStatus.PUBLISHED)
    earlier = Chapter(NovelId("novel-1"), ChapterId("chapter-1"), "Earlier", 1)

    assert chapters.save(later) == later
    assert chapters.save(earlier) == earlier
    assert chapters.list_by_novel(NovelId("novel-1")) == [earlier, later]
    published = Chapter(NovelId("novel-1"), ChapterId("chapter-2"), "Later revised", 2, ChapterStatus.PUBLISHED)
    assert chapters.save(published) == published
    assert chapters.list_by_novel(NovelId("novel-1"))[1] == published


def test_sqlalchemy_library_repository_counts_favorites_per_novel() -> None:
    novels, library, _ = _repositories()
    novels.save(
        Novel(
            id=NovelId("novel-1"), title="Title", author_id=UserId("author-1"),
            status=NovelStatus.PUBLISHED, created_at="2026-08-01", updated_at="2026-08-01",
        )
    )
    library.save(LibraryEntry(UserId("reader-1"), NovelId("novel-1"), "2026-08-02"))
    library.save(LibraryEntry(UserId("reader-2"), NovelId("novel-1"), "2026-08-02"))

    assert library.count_by_novel(NovelId("novel-1")) == 2
    assert library.count_by_novel(NovelId("novel-2")) == 0


def _draft(novel_id: str, isbn: str | None = None) -> Novel:
    return Novel(
        id=NovelId(novel_id),
        title=novel_id,
        author_id=UserId("author-1"),
        status=NovelStatus.DRAFT,
        created_at="2026-08-01T00:00:00+00:00",
        updated_at="2026-08-01T00:00:00+00:00",
        isbn=isbn,
    )


def test_sqlalchemy_novel_repository_reports_duplicate_isbn_as_conflict() -> None:
    novels, _, _ = _repositories()
    novels.save(_draft("novel-1", "978-1"))
    novels.save(_draft("novel-2"))
    novels.save(_draft("novel-3"))

    with pytest.raises(DuplicateIsbnError):
        novels.save(_draft("novel-4", "978-1"))
    with pytest.raises(DuplicateIsbnError):
        novels.save(dataclasses.replace(_draft("novel-2"), isbn="978-1"))

    assert novels.get(NovelId("novel-4")) is None
    assert novels.get(NovelId("novel-2")).isbn is None
    assert novels.save(dataclasses.replace(_draft("novel-1", "978-1"), title="Renamed")).title == "Renamed"
    assert novels.count_all() == 3


def test_sqlalchemy_novel_repository_maps_a_racing_isbn_constraint_to_conflict() -> None:
    novels, _, _ = _repositories()
    novels.save(_draft("novel-1", "978-1"))

    # Simulate a concurrent writer: the pre-check sees no conflict, the commit
    # does, and the re-check after rollback finds the other novel.
    original_scalar = Session.scalar
    calls = {"count": 0}

    def first_check_misses(self, *args, **kwargs):
        calls["count"] += 1
        return None if calls["count"] == 1 else original_scalar(self, *args, **kwargs)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(Session, "scalar", first_check_misses)
        with pytest.raises(DuplicateIsbnError):
            novels.save(_draft("novel-2", "978-1"))

    assert novels.get(NovelId("novel-2")) is None


def test_sqlalchemy_library_repository_keeps_the_original_favorite_timestamp() -> None:
    novels, library, _ = _repositories()
    novels.save(_draft("novel-1"))
    first = LibraryEntry(UserId("reader-1"), NovelId("novel-1"), "2026-08-01T00:00:00+00:00")
    repeat = LibraryEntry(UserId("reader-1"), NovelId("novel-1"), "2026-09-01T00:00:00+00:00")

    assert library.save(first) == first
    assert library.save(repeat) == first
    assert library.list_by_user(UserId("reader-1")) == [first]


def test_sqlalchemy_novel_repository_does_not_report_other_integrity_errors_as_isbn_conflicts() -> None:
    novels, _, _ = _repositories()
    invalid = dataclasses.replace(_draft("novel-1"), title=None)

    with pytest.raises(IntegrityError):
        novels.save(invalid)
    with pytest.raises(IntegrityError):
        novels.save(dataclasses.replace(_draft("novel-2", "978-1"), title=None))

    assert novels.count_all() == 0


def test_sqlalchemy_novel_repository_stores_and_compares_normalized_isbns() -> None:
    novels, _, _ = _repositories()

    saved = novels.save(_draft("novel-1", " 0-306-40615-x "))

    assert saved.isbn == "030640615X"
    assert novels.get(NovelId("novel-1")).isbn == "030640615X"
    with pytest.raises(DuplicateIsbnError):
        novels.save(_draft("novel-2", "0 306 40615 X"))


def test_sqlalchemy_novel_repository_renames_only_the_authors_stale_novels() -> None:
    novels, _, _ = _repositories()

    def novel(novel_id: str, author_id: str, author_name: str | None) -> Novel:
        return Novel(
            id=NovelId(novel_id), title=novel_id, author_id=UserId(author_id), status=NovelStatus.DRAFT,
            created_at="2026-08-01T00:00:00+00:00", updated_at="2026-08-01T00:00:00+00:00", author_name=author_name,
        )

    for item in (
        novel("a", "author-1", "Old Name"),
        novel("b", "author-1", None),
        novel("c", "author-1", "New Name"),
        novel("d", "author-2", "Old Name"),
    ):
        novels.save(item)

    assert novels.rename_author(UserId("author-1"), "New Name") == 2
    assert [novels.get(NovelId(novel_id)).author_name for novel_id in "abcd"] == ["New Name"] * 3 + ["Old Name"]
    assert novels.get(NovelId("a")).updated_at == "2026-08-01T00:00:00+00:00"
    assert novels.rename_author(UserId("author-1"), "New Name") == 0
    assert novels.rename_author(UserId("author-1"), "new name") == 3
    assert novels.rename_author(UserId("nobody"), "Anyone") == 0


def test_sqlalchemy_rename_author_compares_bytes_on_mysql() -> None:
    from sqlalchemy.dialects import mysql

    from albedo_novels_infrastructure.persistence import sqlalchemy as persistence

    executed: list[str] = []

    class _Result:
        rowcount = 1

    class _Session:
        def __enter__(self) -> "_Session":
            return self

        def __exit__(self, *_: object) -> None:
            return None

        def get_bind(self):  # noqa: ANN202
            return create_engine("mysql+mysqlconnector://user:pass@localhost/db")

        def execute(self, statement):  # noqa: ANN001, ANN202
            executed.append(str(statement.compile(dialect=mysql.dialect())))
            return _Result()

        def commit(self) -> None:
            return None

    assert persistence.SqlAlchemyNovelRepository(_Session).rename_author(UserId("author-1"), "Name") == 1
    assert "CAST(novels.author_name AS BINARY) != CAST(%s AS BINARY)" in executed[0]
