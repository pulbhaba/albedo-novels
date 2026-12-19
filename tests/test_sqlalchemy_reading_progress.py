"""Reader navigation and reading progress on SQL, including aggregate query counts.

Runs on SQLite. Set ``NOVELS_TEST_MYSQL_URL`` (a MySQL URL whose database may
be dropped and recreated) to run the same tests against MySQL as well.
"""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
import os

import pytest
from sqlalchemy import create_engine, event, inspect, select
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import sessionmaker

from albedo_novels_core.domain.models import ChapterContent, ChapterId, NovelId, ReadingProgress, UserId
from albedo_novels_infrastructure.composition import backfill_published_chapter_word_counts
from albedo_novels_infrastructure.persistence.in_memory import InMemoryContentStorage
from albedo_novels_infrastructure.persistence.migrations import MIGRATIONS, run_migrations
from albedo_novels_infrastructure.persistence.sqlalchemy import (
    ChapterRow,
    ReadingProgressRow,
    SqlAlchemyChapterRepository,
    SqlAlchemyGenreRepository,
    SqlAlchemyLibraryRepository,
    SqlAlchemyNovelQueries,
    SqlAlchemyNovelRepository,
    SqlAlchemyReadingProgressRepository,
    SqlAlchemyReadingQueries,
    TransactionalSessions,
    initialize_database_schema,
)

import reading_fixtures as scenarios
from reading_fixtures import INVALID_PROGRESS, READER, ReadingWorld


BACKENDS = ["sqlite"] + (["mysql"] if os.getenv("NOVELS_TEST_MYSQL_URL") else [])


@pytest.fixture(params=BACKENDS)
def database_url(request: pytest.FixtureRequest, tmp_path) -> Iterator[str]:
    if request.param == "sqlite":
        yield f"sqlite:///{tmp_path / 'reading.db'}"
        return
    url = make_url(os.environ["NOVELS_TEST_MYSQL_URL"])
    server = create_engine(url.set(database="mysql"))
    with server.begin() as connection:
        connection.exec_driver_sql(f"DROP DATABASE IF EXISTS `{url.database}`")
    server.dispose()
    yield url.render_as_string(hide_password=False)


@pytest.fixture
def engine(database_url: str) -> Iterator[Engine]:
    initialize_database_schema(database_url)
    engine = create_engine(database_url)
    yield engine
    engine.dispose()


@pytest.fixture
def sessions(engine: Engine) -> TransactionalSessions:
    return TransactionalSessions(sessionmaker(bind=engine, expire_on_commit=False))


@pytest.fixture
def world(sessions: TransactionalSessions) -> ReadingWorld:
    return ReadingWorld(
        SqlAlchemyNovelRepository(sessions),
        SqlAlchemyChapterRepository(sessions),
        InMemoryContentStorage(),
        SqlAlchemyLibraryRepository(sessions),
        SqlAlchemyReadingProgressRepository(sessions),
        queries=SqlAlchemyNovelQueries(sessions),
        reading=SqlAlchemyReadingQueries(sessions),
        genres=SqlAlchemyGenreRepository(sessions),
        uow=sessions,
    )


def test_numbering_skips_drafts(world: ReadingWorld) -> None:
    scenarios.check_numbering_skips_drafts(world)


def test_numbering_follows_reorder_unpublish_and_delete(world: ReadingWorld) -> None:
    scenarios.check_numbering_follows_reorder_unpublish_and_delete(world)


def test_reader_word_counts_ignore_unpublished_edits(world: ReadingWorld) -> None:
    scenarios.check_reader_word_counts_ignore_unpublished_edits(world)


def test_progress_round_trip_and_reader_views(world: ReadingWorld) -> None:
    scenarios.check_progress_round_trip_and_reader_views(world)


def test_library_reading_states_cover_every_item(world: ReadingWorld) -> None:
    scenarios.check_library_reading_states_cover_every_item(world)


def test_progress_on_an_unpublished_chapter_reads_as_none(world: ReadingWorld) -> None:
    scenarios.check_progress_on_an_unpublished_chapter_reads_as_none(world)


def test_progress_is_deleted_with_its_chapter_and_novel(world: ReadingWorld) -> None:
    scenarios.check_progress_is_deleted_with_its_chapter_and_novel(world)


def test_progress_requires_a_published_chapter_of_a_visible_novel(world: ReadingWorld) -> None:
    scenarios.check_progress_requires_a_published_chapter_of_a_visible_novel(world)


@pytest.mark.parametrize(("chapter_id", "position", "field"), INVALID_PROGRESS[:2] + INVALID_PROGRESS[-3:])
def test_progress_validation(world: ReadingWorld, chapter_id: object, position: object, field: str) -> None:
    scenarios.check_progress_validation(world, chapter_id, position, field)


def test_position_keeps_double_precision(world: ReadingWorld) -> None:
    serial = world.serial()

    world.save(serial.novel_id, serial.a, 0.123456789012)

    assert world.novels.get_progress(READER, serial.novel_id).progress.position == 0.123456789012


def test_repository_upserts_one_row_per_user_and_novel(sessions: TransactionalSessions, world: ReadingWorld) -> None:
    serial = world.serial()
    repository = SqlAlchemyReadingProgressRepository(sessions)

    for chapter_id, position in ((serial.a, 0.1), (serial.b, None)):
        repository.save(ReadingProgress(READER.user_id, serial.novel_id, chapter_id, position, "2026-12-20T01:00:00+00:00"))

    with sessions() as session:
        rows = session.scalars(select(ReadingProgressRow)).all()
    assert [(row.chapter_id, row.position) for row in rows] == [(serial.b, None)]
    assert repository.get(UserId("nobody"), serial.novel_id) is None


@contextmanager
def _recorded(engine: Engine, selects: bool) -> Iterator[list[str]]:
    """Record the SELECT statements (or every other statement) the engine runs."""
    statements: list[str] = []

    def record(conn, cursor, statement, parameters, context, executemany) -> None:  # noqa: ANN001
        if statement.lstrip().upper().startswith("SELECT") == selects:
            statements.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    try:
        yield statements
    finally:
        event.remove(engine, "before_cursor_execute", record)


def test_library_uses_a_fixed_number_of_queries(engine: Engine, world: ReadingWorld) -> None:
    serials = [world.serial(f"Novel {index}") for index in range(5)]
    world.novels.add_favorite(READER, serials[0].novel_id)
    world.save(serials[0].novel_id, serials[0].b)

    with _recorded(engine, selects=True) as single:
        world.novels.list_library(READER)
    for serial in serials[1:]:
        world.novels.add_favorite(READER, serial.novel_id)
        world.save(serial.novel_id, serial.c)
    with _recorded(engine, selects=True) as many:
        items = world.novels.list_library(READER)

    assert len(items) == 5
    assert all(item.reading.progress is not None for item in items)
    assert len(many) == len(single)


def test_reader_reads_issue_no_writes(engine: Engine, world: ReadingWorld) -> None:
    serial = world.serial()
    world.novels.add_favorite(READER, serial.novel_id)
    world.save(serial.novel_id, serial.b, 0.5)
    with _recorded(engine, selects=False) as writes:
        world.chapters.list_chapters(READER, serial.novel_id)
        world.drafts.get_published(READER, serial.novel_id, serial.b)
        world.novels.get_progress(READER, serial.novel_id)
        world.novels.get_novel_detail(READER, serial.novel_id)
        world.novels.list_library(READER)

    assert writes == []


@pytest.mark.skipif("mysql" not in BACKENDS, reason="foreign keys are enforced on MySQL only")
def test_mysql_foreign_keys_cascade_progress_deletes(engine: Engine, world: ReadingWorld, database_url: str) -> None:
    if not database_url.startswith("mysql"):
        pytest.skip("foreign keys are enforced on MySQL only")
    serial = world.serial()
    world.save(serial.novel_id, serial.b)
    world.save(serial.novel_id, serial.c, user=scenarios.OTHER_READER)

    with engine.begin() as connection:
        connection.execute(ChapterRow.__table__.delete().where(ChapterRow.id == serial.b))
    assert world.progress.get(READER.user_id, serial.novel_id) is None
    with engine.begin() as connection:
        connection.exec_driver_sql("DELETE FROM chapters WHERE novel_id = %s", (serial.novel_id,))
        connection.exec_driver_sql("DELETE FROM novels WHERE id = %s", (serial.novel_id,))
    assert world.progress.get(scenarios.OTHER_READER.user_id, serial.novel_id) is None


def test_reading_progress_migration_is_idempotent(tmp_path) -> None:
    engine = create_engine(f"sqlite:///{tmp_path / 'migrate.db'}")
    try:
        assert run_migrations(engine, MIGRATIONS[:6])[-1] == "0006"
        assert "reading_progress" not in inspect(engine).get_table_names()

        assert run_migrations(engine, MIGRATIONS[:7]) == ["0007"]

        inspector = inspect(engine)
        assert {column["name"] for column in inspector.get_columns("reading_progress")} == {
            "user_id", "novel_id", "chapter_id", "position", "updated_at",
        }
        assert {index["name"] for index in inspector.get_indexes("reading_progress")} >= {
            "reading_progress_novel_idx", "reading_progress_chapter_idx",
        }
        assert {key["referred_table"] for key in inspector.get_foreign_keys("reading_progress")} == {"novels", "chapters"}
        # Interrupted after the table was created: applying 0007 again is a no-op.
        with engine.begin() as connection:
            connection.exec_driver_sql("DROP INDEX reading_progress_chapter_idx")
            MIGRATIONS[6].apply(connection)
        assert "reading_progress_chapter_idx" in {index["name"] for index in inspect(engine).get_indexes("reading_progress")}
        assert run_migrations(engine, MIGRATIONS[:7]) == []
    finally:
        engine.dispose()


def test_progress_ids_round_trip_as_domain_types(world: ReadingWorld) -> None:
    serial = world.serial()
    world.save(serial.novel_id, serial.a)

    stored = world.progress.get(READER.user_id, serial.novel_id)

    assert (stored.novel_id, stored.chapter_id, stored.user_id) == (NovelId(serial.novel_id), ChapterId(serial.a), READER.user_id)


def test_published_word_count_migration_and_backfill(tmp_path) -> None:
    url = f"sqlite:///{tmp_path / 'words.db'}"
    engine = create_engine(url)
    try:
        run_migrations(engine, MIGRATIONS[:7])
        with engine.begin() as connection:
            connection.exec_driver_sql(
                "INSERT INTO novels (id, title, author_id, status, created_at, updated_at, completion_status)"
                " VALUES ('n', 'Serial', 'author-1', 'published', '2026-01-01', '2026-01-01', 'ongoing')"
            )
            for chapter_id, order, status, words, published, latest in (
                ("clean", 1, "published", 3, 1, 1),
                ("pending", 2, "published", 9, 1, 2),
                ("draft", 3, "draft", 5, None, 1),
            ):
                connection.exec_driver_sql(
                    "INSERT INTO chapters (id, novel_id, title, display_order, status, word_count,"
                    f" published_version, latest_version) VALUES ('{chapter_id}', 'n', 'T', {order}, '{status}',"
                    f" {words}, {'NULL' if published is None else published}, {latest})"
                )

        assert run_migrations(engine, MIGRATIONS[:8]) == ["0008"]
        with engine.connect() as connection:
            counts = dict(connection.exec_driver_sql("SELECT id, published_word_count FROM chapters").all())
        assert counts == {"clean": 3, "pending": None, "draft": None}
        assert run_migrations(engine, MIGRATIONS[:8]) == []

        content = InMemoryContentStorage()
        content.save(ChapterContent(NovelId("n"), ChapterId("pending"), 1, "Published two", "2026-01-01", UserId("author-1")))
        sessions = sessionmaker(bind=engine, expire_on_commit=False)
        assert backfill_published_chapter_word_counts(sessions, content) == 1
        assert backfill_published_chapter_word_counts(sessions, content) == 0
        with engine.connect() as connection:
            counts = dict(connection.exec_driver_sql("SELECT id, published_word_count FROM chapters").all())
        assert counts == {"clean": 3, "pending": 2, "draft": None}
    finally:
        engine.dispose()
