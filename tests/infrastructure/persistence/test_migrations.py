"""Schema migration runner tests on SQLite."""
from __future__ import annotations

import logging

import pytest
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import sessionmaker

from albedo_novels_core.domain.metadata import DEFAULT_GENRES
from albedo_novels_core.application import ChapterContentUseCases
from albedo_novels_core.domain.models import ChapterContent, ChapterId, CompletionStatus, NovelId, UserContext, UserId
from albedo_novels_infrastructure.composition import backfill_legacy_chapter_versions
from albedo_novels_infrastructure.persistence.in_memory import InMemoryContentStorage
from albedo_novels_infrastructure.persistence.migrations import MIGRATIONS, Migration, run_migrations
from albedo_novels_infrastructure.persistence.sqlalchemy import (
    Base,
    SqlAlchemyChapterRepository,
    SqlAlchemyGenreRepository,
    SqlAlchemyNovelRepository,
    initialize_database_schema,
)


ALL_VERSIONS = [migration.version for migration in MIGRATIONS]

# The schema of a database created before migrations existed and before
# chapter publishing: no ``chapters.status`` column and no status index,
# exactly like the long-lived local MySQL database.
LEGACY_SCHEMA = (
    "CREATE TABLE novels ("
    " id VARCHAR(255) NOT NULL PRIMARY KEY, title VARCHAR(255) NOT NULL, author_id VARCHAR(255) NOT NULL,"
    " status VARCHAR(16) NOT NULL, created_at VARCHAR(64) NOT NULL, updated_at VARCHAR(64) NOT NULL,"
    " isbn VARCHAR(32) UNIQUE, last_modified_user_id VARCHAR(255),"
    " CONSTRAINT novels_status_check CHECK (status IN ('draft', 'published')))",
    "CREATE TABLE library_entries ("
    " user_id VARCHAR(255) NOT NULL, novel_id VARCHAR(255) NOT NULL REFERENCES novels (id) ON DELETE CASCADE,"
    " created_at VARCHAR(64) NOT NULL, PRIMARY KEY (user_id, novel_id))",
    "CREATE TABLE chapters ("
    " id VARCHAR(255) NOT NULL PRIMARY KEY, novel_id VARCHAR(255) NOT NULL REFERENCES novels (id) ON DELETE CASCADE,"
    " title VARCHAR(255) NOT NULL, display_order INTEGER NOT NULL,"
    " CONSTRAINT chapters_novel_order_unique UNIQUE (novel_id, display_order))",
)

LEGACY_ROWS = (
    "INSERT INTO novels VALUES ('n-old', 'Oldest', 'writer-1', 'published', '2026-01-01', '2026-01-05', '978-1', 'writer-1')",
    "INSERT INTO novels VALUES ('n-dup', 'Duplicate', 'writer-2', 'draft', '2026-02-01', '2026-02-01', '9781', NULL)",
    "INSERT INTO novels VALUES ('n-x', 'Lowercase X', 'writer-3', 'draft', '2026-03-01', '2026-03-01', '0-306-40615-x', NULL)",
    "INSERT INTO novels VALUES ('n-none', 'No ISBN', 'writer-3', 'draft', '2026-04-01', '2026-04-01', NULL, NULL)",
    "INSERT INTO library_entries VALUES ('reader-1', 'n-old', '2026-01-06')",
    "INSERT INTO chapters VALUES ('c-1', 'n-old', 'Opening', 1)",
    "INSERT INTO chapters VALUES ('c-2', 'n-old', 'Second', 2)",
)


@pytest.fixture
def legacy_url(tmp_path) -> str:
    url = f"sqlite:///{tmp_path / 'legacy.db'}"
    engine = create_engine(url)
    try:
        with engine.begin() as connection:
            for statement in (*LEGACY_SCHEMA, *LEGACY_ROWS):
                connection.exec_driver_sql(statement)
    finally:
        engine.dispose()
    return url


def _snapshot(engine) -> dict[str, list[tuple]]:
    with engine.connect() as connection:
        return {
            table: [tuple(row) for row in connection.exec_driver_sql(f"SELECT * FROM {table} ORDER BY 1, 2").all()]
            for table in ("novels", "library_entries", "chapters", "genres", "schema_migrations")
        }


def _assert_matches_models(engine) -> None:
    inspector = inspect(engine)
    for table in Base.metadata.sorted_tables:
        migrated = {column["name"] for column in inspector.get_columns(table.name)}
        assert migrated == set(table.columns.keys()), table.name


def test_fresh_database_gets_the_model_schema_and_seeded_genres(tmp_path) -> None:
    engine = create_engine(f"sqlite:///{tmp_path / 'fresh.db'}")
    try:
        assert run_migrations(engine) == ALL_VERSIONS
        _assert_matches_models(engine)
        assert "chapters_novel_status_idx" in {index["name"] for index in inspect(engine).get_indexes("chapters")}
        genres = SqlAlchemyGenreRepository(sessionmaker(bind=engine))
        assert genres.list_genres() == list(DEFAULT_GENRES)
    finally:
        engine.dispose()


def test_legacy_database_upgrades_keeping_its_data(legacy_url: str, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger="albedo_novels.migrations"):
        initialize_database_schema(legacy_url)

    engine = create_engine(legacy_url)
    try:
        _assert_matches_models(engine)
        sessions = sessionmaker(bind=engine, expire_on_commit=False)
        novels = SqlAlchemyNovelRepository(sessions)
        oldest = novels.get(NovelId("n-old"))
        assert oldest is not None
        assert (oldest.title, oldest.author_id, oldest.updated_at) == ("Oldest", "writer-1", "2026-01-05")
        assert oldest.author_name == "writer-1"
        assert oldest.completion_status is CompletionStatus.ONGOING
        assert (oldest.synopsis, oldest.cover_url, oldest.genres, oldest.tags) == ("", None, (), ())
        # ISBNs are normalized; the oldest novel keeps a duplicated ISBN.
        assert oldest.isbn == "9781"
        assert novels.get(NovelId("n-dup")).isbn is None
        assert novels.get(NovelId("n-x")).isbn == "030640615X"
        assert novels.get(NovelId("n-none")).isbn is None
        assert "n-dup" in caplog.text and "9781" in caplog.text
        chapters = SqlAlchemyChapterRepository(sessions).list_by_novel(NovelId("n-old"))
        assert [(chapter.title, chapter.status.value, chapter.published_at) for chapter in chapters] == [
            ("Opening", "draft", None),
            ("Second", "draft", None),
        ]
        with engine.connect() as connection:
            assert connection.exec_driver_sql("SELECT COUNT(*) FROM library_entries").scalar_one() == 1
    finally:
        engine.dispose()


def test_running_migrations_twice_is_a_no_op(legacy_url: str) -> None:
    engine = create_engine(legacy_url)
    try:
        assert run_migrations(engine) == ALL_VERSIONS
        before = _snapshot(engine)
        assert run_migrations(engine) == []
        assert _snapshot(engine) == before
    finally:
        engine.dispose()


def test_published_chapters_get_a_publication_time_from_the_novel(tmp_path) -> None:
    url = f"sqlite:///{tmp_path / 'published.db'}"
    engine = create_engine(url)
    try:
        # A database from the previous release: chapters already have status.
        run_migrations(engine, MIGRATIONS[:2])
        with engine.begin() as connection:
            connection.exec_driver_sql(
                "INSERT INTO novels (id, title, author_id, status, created_at, updated_at)"
                " VALUES ('n-1', 'Live', 'writer-1', 'published', '2026-01-01', '2026-01-09')"
            )
            connection.exec_driver_sql(
                "INSERT INTO chapters (id, novel_id, title, display_order, status)"
                " VALUES ('c-1', 'n-1', 'One', 1, 'published'), ('c-2', 'n-1', 'Two', 2, 'draft')"
            )

        assert run_migrations(engine) == ALL_VERSIONS[2:]

        chapters = SqlAlchemyChapterRepository(sessionmaker(bind=engine)).list_by_novel(NovelId("n-1"))
        assert [chapter.published_at for chapter in chapters] == ["2026-01-09", None]
    finally:
        engine.dispose()


def test_migrations_tolerate_a_schema_created_without_the_runner(tmp_path) -> None:
    """Every migration inspects before changing, so re-running partial work is safe."""
    engine = create_engine(f"sqlite:///{tmp_path / 'created.db'}")
    try:
        Base.metadata.create_all(engine)

        assert run_migrations(engine) == ALL_VERSIONS
        _assert_matches_models(engine)
        assert len(SqlAlchemyGenreRepository(sessionmaker(bind=engine)).list_genres()) == len(DEFAULT_GENRES)
    finally:
        engine.dispose()


def test_a_failing_migration_is_not_recorded_and_stops_later_ones(tmp_path) -> None:
    engine = create_engine(f"sqlite:///{tmp_path / 'failing.db'}")
    applied: list[str] = []

    def fail(_connection) -> None:
        raise RuntimeError("boom")

    migrations = (
        Migration("a", "first", lambda _connection: applied.append("a")),
        Migration("b", "fails", fail),
        Migration("c", "never", lambda _connection: applied.append("c")),
    )
    try:
        with pytest.raises(RuntimeError, match="boom"):
            run_migrations(engine, migrations)
        with engine.connect() as connection:
            recorded = [row[0] for row in connection.exec_driver_sql("SELECT version FROM schema_migrations")]
        assert recorded == ["a"]
        assert applied == ["a"]
    finally:
        engine.dispose()


def test_chapter_lifecycle_migration_backfills_existing_chapters(legacy_url: str) -> None:
    engine = create_engine(legacy_url)
    try:
        # Bring the old database to the schema just before 0006 and publish one chapter there.
        assert run_migrations(engine, MIGRATIONS[:5]) == ALL_VERSIONS[:5]
        with engine.begin() as connection:
            connection.exec_driver_sql(
                "UPDATE chapters SET status = 'published', published_at = '2026-01-04' WHERE id = 'c-1'"
            )

        assert run_migrations(engine) == ALL_VERSIONS[5:]
        _assert_matches_models(engine)
        with engine.connect() as connection:
            rows = connection.exec_driver_sql(
                "SELECT id, created_at, updated_at, last_published_at, word_count, published_version, latest_version"
                " FROM chapters ORDER BY id"
            ).all()
        assert [tuple(row) for row in rows] == [
            ("c-1", "2026-01-01", "2026-01-04", "2026-01-04", 0, None, None),
            ("c-2", "2026-01-01", "2026-01-05", None, 0, None, None),
        ]
        assert run_migrations(engine) == []

        # Bodies live in content storage. Readers derive the versions without
        # writing; the backfill persists them, once.
        sessions = sessionmaker(bind=engine, expire_on_commit=False)
        content = InMemoryContentStorage()
        for version in (1, 2):
            content.save(ChapterContent(NovelId("n-old"), ChapterId("c-1"), version, f"Text v{version}", "2026-01-02", UserId("writer-1")))
        reader = UserContext(UserId("reader-1"), frozenset({"ROLE_USER"}))
        published = ChapterContentUseCases(
            SqlAlchemyNovelRepository(sessions), content, _Clock(), SqlAlchemyChapterRepository(sessions)
        ).get_published(reader, NovelId("n-old"), ChapterId("c-1"))
        assert (published.content.version, published.content.body) == (2, "Text v2")
        assert SqlAlchemyChapterRepository(sessions).get(NovelId("n-old"), ChapterId("c-1")).needs_reconciliation

        assert backfill_legacy_chapter_versions(sessions, content) == 2
        assert backfill_legacy_chapter_versions(sessions, content) == 0
        stored = SqlAlchemyChapterRepository(sessions).get(NovelId("n-old"), ChapterId("c-1"))
        assert (stored.latest_version, stored.published_version, stored.word_count) == (2, 2, 2)
        assert not stored.has_unpublished_changes
        unpublished = SqlAlchemyChapterRepository(sessions).get(NovelId("n-old"), ChapterId("c-2"))
        assert (unpublished.latest_version, unpublished.published_version, unpublished.title) == (0, None, "Second")
    finally:
        engine.dispose()


class _Clock:
    def utcnow_iso(self) -> str:
        return "2026-12-20T00:00:00+00:00"


def test_moderation_migration_leaves_every_novel_visible_and_genre_active(legacy_url: str) -> None:
    engine = create_engine(legacy_url)
    try:
        assert run_migrations(engine, MIGRATIONS[:8]) == ALL_VERSIONS[:8]
        with engine.begin() as connection:
            connection.exec_driver_sql("INSERT INTO novel_genres VALUES ('n-old', 'fantasy', 1)")

        assert run_migrations(engine) == ["0009", "0010"]
        _assert_matches_models(engine)
        assert "novels_moderation_state_idx" in {index["name"] for index in inspect(engine).get_indexes("novels")}
        with engine.connect() as connection:
            novels = connection.exec_driver_sql(
                "SELECT id, moderation_state, moderation_reason, moderated_by, moderated_at FROM novels ORDER BY id"
            ).all()
            retired = set(connection.exec_driver_sql("SELECT retired FROM genres").scalars())
        assert [tuple(row) for row in novels] == [
            (novel_id, "published", None, None, None) for novel_id in ("n-dup", "n-none", "n-old", "n-x")
        ]
        assert retired == {0}
        assert run_migrations(engine) == []

        sessions = sessionmaker(bind=engine, expire_on_commit=False)
        novel = SqlAlchemyNovelRepository(sessions).get(NovelId("n-old"))
        assert (novel.is_taken_down, novel.genres) == (False, ("fantasy",))
        assert len(SqlAlchemyGenreRepository(sessions).list_genres()) == len(DEFAULT_GENRES)
    finally:
        engine.dispose()


def test_cover_image_migration_adds_empty_cover_columns(legacy_url: str) -> None:
    engine = create_engine(legacy_url)
    try:
        assert run_migrations(engine, MIGRATIONS[:9]) == ALL_VERSIONS[:9]
        # Interrupted DDL: one column already exists; the migration is safe to run again.
        with engine.begin() as connection:
            connection.exec_driver_sql("ALTER TABLE novels ADD COLUMN cover_image_hash VARCHAR(64)")

        assert run_migrations(engine) == ["0010"]
        _assert_matches_models(engine)
        sessions = sessionmaker(bind=engine, expire_on_commit=False)
        assert SqlAlchemyNovelRepository(sessions).get(NovelId("n-old")).cover_image is None
    finally:
        engine.dispose()
