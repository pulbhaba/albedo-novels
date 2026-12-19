"""Chapter lifecycle on SQL: ordering under the unique constraint, cascades, and units of work.

Runs on SQLite. Set ``NOVELS_TEST_MYSQL_URL`` (a MySQL URL whose database may
be dropped and recreated) to run the same tests against MySQL as well.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import os
import threading
from typing import Any, Iterator

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import sessionmaker

from albedo_novels_core.application import ValidationError
from albedo_novels_core.domain.models import (
    Chapter,
    ChapterContent,
    ChapterId,
    ChapterStatus,
    LibraryEntry,
    Novel,
    NovelId,
    NovelStatus,
    UserContext,
    UserId,
)
from albedo_novels_infrastructure.composition import build_mysql_http_strategies
from albedo_novels_infrastructure.http import HttpApplication, HttpRequest
from albedo_novels_infrastructure.persistence.in_memory import InMemoryContentStorage, InMemoryCoverImageStorage
from albedo_novels_infrastructure.persistence.sqlalchemy import (
    ChapterRow,
    LibraryEntryRow,
    NovelGenreRow,
    NovelTagRow,
    SqlAlchemyChapterRepository,
    SqlAlchemyLibraryRepository,
    SqlAlchemyNovelRepository,
    TransactionalSessions,
    initialize_database_schema,
)


NOVEL = NovelId("novel-1")
BACKENDS = ["sqlite"] + (["mysql"] if os.getenv("NOVELS_TEST_MYSQL_URL") else [])


@pytest.fixture(params=BACKENDS)
def database_url(request: pytest.FixtureRequest, tmp_path) -> Iterator[str]:
    if request.param == "sqlite":
        yield f"sqlite:///{tmp_path / 'chapters.db'}"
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
    engine = create_engine(database_url, connect_args={"timeout": 30} if database_url.startswith("sqlite") else {})
    yield engine
    engine.dispose()


@pytest.fixture
def sessions(engine: Engine) -> TransactionalSessions:
    factory = TransactionalSessions(sessionmaker(bind=engine, expire_on_commit=False))
    SqlAlchemyNovelRepository(factory).save(_novel(NOVEL))
    return factory


def _novel(novel_id: NovelId, author: str = "author-1", status: NovelStatus = NovelStatus.DRAFT) -> Novel:
    return Novel(
        id=novel_id,
        title="Serial",
        author_id=UserId(author),
        status=status,
        created_at="2026-12-20T00:00:00+00:00",
        updated_at="2026-12-20T00:00:00+00:00",
        genres=("fantasy",),
        tags=("dragons",),
    )


def _chapter(chapter_id: str, novel_id: NovelId = NOVEL) -> Chapter:
    return Chapter(novel_id, ChapterId(chapter_id), chapter_id.upper(), 0, latest_version=0)


def _orders(chapters: SqlAlchemyChapterRepository, novel_id: NovelId = NOVEL) -> list[tuple[str, int]]:
    return [(chapter.chapter_id, chapter.display_order) for chapter in chapters.list_by_novel(novel_id)]


def test_chapter_round_trips_lifecycle_fields(sessions: TransactionalSessions) -> None:
    chapters = SqlAlchemyChapterRepository(sessions)
    chapter = Chapter(
        NOVEL, ChapterId("c1"), "Opening", 1, ChapterStatus.PUBLISHED,
        published_at="2026-12-20T00:00:01+00:00", created_at="2026-12-20T00:00:00+00:00",
        updated_at="2026-12-20T00:00:02+00:00", last_published_at="2026-12-20T00:00:03+00:00",
        word_count=42, published_version=2, latest_version=3,
    )

    chapters.save(chapter)

    assert chapters.get(NOVEL, ChapterId("c1")) == chapter
    assert chapters.get(NovelId("other"), ChapterId("c1")) is None
    assert chapters.get(NOVEL, ChapterId("c1"), for_update=True) == chapter


def test_create_appends_and_retries_when_another_writer_takes_the_order(
    sessions: TransactionalSessions, monkeypatch: pytest.MonkeyPatch
) -> None:
    chapters = SqlAlchemyChapterRepository(sessions)
    assert chapters.create(_chapter("a")).display_order == 1
    real = SqlAlchemyChapterRepository._next_display_order
    calls = iter([1])  # The first attempt sees a stale order that "a" already holds.
    monkeypatch.setattr(
        SqlAlchemyChapterRepository,
        "_next_display_order",
        staticmethod(lambda session, novel_id: next(calls, None) or real(session, novel_id)),
    )

    created = chapters.create(_chapter("b"))

    assert created.display_order == 2
    assert _orders(chapters) == [("a", 1), ("b", 2)]


def test_concurrent_creates_get_distinct_contiguous_orders(sessions: TransactionalSessions) -> None:
    chapters = SqlAlchemyChapterRepository(sessions)
    start = threading.Barrier(8)

    def create(index: int) -> int:
        start.wait()
        return chapters.create(_chapter(f"c{index}")).display_order

    with ThreadPoolExecutor(max_workers=8) as pool:
        orders = list(pool.map(create, range(8)))

    assert sorted(orders) == list(range(1, 9))
    assert [order for _, order in _orders(chapters)] == list(range(1, 9))


def test_reorder_swaps_orders_atomically_despite_the_unique_constraint(sessions: TransactionalSessions) -> None:
    chapters = SqlAlchemyChapterRepository(sessions)
    for name in "abcd":
        chapters.create(_chapter(name))

    chapters.reorder(NOVEL, [ChapterId(name) for name in "dbca"])

    assert _orders(chapters) == [("d", 1), ("b", 2), ("c", 3), ("a", 4)]
    with pytest.raises(ValidationError):
        chapters.reorder(NOVEL, [ChapterId(name) for name in "abc"])
    with pytest.raises(ValidationError):
        chapters.reorder(NOVEL, [ChapterId(name) for name in "abcx"])
    assert _orders(chapters) == [("d", 1), ("b", 2), ("c", 3), ("a", 4)]


def test_a_reorder_that_fails_midway_changes_nothing(
    sessions: TransactionalSessions, monkeypatch: pytest.MonkeyPatch
) -> None:
    chapters = SqlAlchemyChapterRepository(sessions)
    for name in "abc":
        chapters.create(_chapter(name))
    original_execute = None
    updates = 0

    def failing_execute(self: Any, statement: Any, *args: Any, **kwargs: Any) -> Any:
        nonlocal updates
        if getattr(statement, "is_update", False):
            updates += 1
            if updates == 3:
                raise RuntimeError("connection lost")
        return original_execute(self, statement, *args, **kwargs)

    from sqlalchemy.orm import Session

    original_execute = Session.execute
    monkeypatch.setattr(Session, "execute", failing_execute)
    with pytest.raises(RuntimeError):
        chapters.reorder(NOVEL, [ChapterId(name) for name in "cba"])
    monkeypatch.setattr(Session, "execute", original_execute)

    assert _orders(chapters) == [("a", 1), ("b", 2), ("c", 3)]


def test_delete_compacts_the_remaining_orders(sessions: TransactionalSessions) -> None:
    chapters = SqlAlchemyChapterRepository(sessions)
    for name in "abcd":
        chapters.create(_chapter(name))

    chapters.delete(NOVEL, ChapterId("b"))
    chapters.delete(NOVEL, ChapterId("missing"))

    assert _orders(chapters) == [("a", 1), ("c", 2), ("d", 3)]
    assert chapters.create(_chapter("e")).display_order == 4


def test_novel_delete_removes_every_dependent_row(sessions: TransactionalSessions) -> None:
    novels = SqlAlchemyNovelRepository(sessions)
    chapters = SqlAlchemyChapterRepository(sessions)
    library = SqlAlchemyLibraryRepository(sessions)
    novels.save(_novel(NovelId("keep")))
    for novel_id in (NOVEL, NovelId("keep")):
        chapters.create(_chapter(f"{novel_id}-c", novel_id))
        library.save(LibraryEntry(UserId("reader-1"), novel_id, "2026-12-20"))

    novels.delete(NOVEL)

    assert novels.get(NOVEL) is None
    with sessions() as session:
        for table in (ChapterRow, LibraryEntryRow, NovelGenreRow, NovelTagRow):
            remaining = session.scalars(select(table.novel_id)).all()
            assert set(remaining) == {"keep"}, table.__tablename__


def test_unit_of_work_commits_together_or_not_at_all(sessions: TransactionalSessions) -> None:
    novels = SqlAlchemyNovelRepository(sessions)
    chapters = SqlAlchemyChapterRepository(sessions)
    chapters.create(_chapter("a"))

    with pytest.raises(RuntimeError):
        with sessions.atomic():
            novels.save(replace(_novel(NOVEL), status=NovelStatus.PUBLISHED))
            chapters.save(replace(chapters.get(NOVEL, ChapterId("a")), status=ChapterStatus.PUBLISHED))
            raise RuntimeError("fail after both writes")

    assert novels.get(NOVEL).status is NovelStatus.DRAFT
    assert chapters.get(NOVEL, ChapterId("a")).status is ChapterStatus.DRAFT

    with sessions.atomic():
        novels.save(replace(_novel(NOVEL), status=NovelStatus.PUBLISHED))
        with sessions.atomic():  # Nested blocks join the outer transaction.
            chapters.save(replace(chapters.get(NOVEL, ChapterId("a"), for_update=True), status=ChapterStatus.PUBLISHED))

    assert novels.get(NOVEL).status is NovelStatus.PUBLISHED
    assert chapters.get(NOVEL, ChapterId("a")).status is ChapterStatus.PUBLISHED


class _Authenticator:
    def __init__(self, user: UserContext) -> None:
        self._user = user

    def authenticate(self, headers: object) -> UserContext:
        return self._user


def test_http_lifecycle_on_sql_keeps_readers_on_the_published_version(
    sessions: TransactionalSessions, monkeypatch: pytest.MonkeyPatch
) -> None:
    content = InMemoryContentStorage()
    strategies = build_mysql_http_strategies(sessions, content_storage=content, cover_storage=InMemoryCoverImageStorage())
    owner = HttpApplication(_Authenticator(UserContext(UserId("author-1"), frozenset({"ROLE_EDITOR"}))), strategies)
    reader = HttpApplication(_Authenticator(UserContext(UserId("reader-1"), frozenset({"ROLE_USER"}))), strategies)
    base = "/manuscripts/novel-1/chapters"

    first = owner.handle(HttpRequest("POST", base, body={"title": "One", "body": "First"})).body
    second = owner.handle(HttpRequest("POST", base, body={})).body
    path = f"{base}/{first['chapterId']}"
    published = owner.handle(HttpRequest("POST", path + "/publish"))
    owner.handle(HttpRequest("PUT", path, body={"body": "Edited"}))
    owner.handle(HttpRequest("PUT", path, body={"body": "Edited again"}))
    reader_view = reader.handle(HttpRequest("GET", f"/novels/novel-1/chapters/{first['chapterId']}"))
    reordered = owner.handle(HttpRequest("PUT", f"{base}/order", body={"chapterIds": [second["chapterId"], first["chapterId"]]}))
    versions = owner.handle(HttpRequest("GET", path + "/versions"))

    assert published.status_code == 200
    assert published.body["publishedVersion"] == 1
    assert reader_view.status_code == 200
    assert (reader_view.body["body"], reader_view.body["version"]) == ("First", 1)
    assert [item["chapterId"] for item in reordered.body["items"]] == [second["chapterId"], first["chapterId"]]
    assert [item["version"] for item in versions.body["items"]] == [2, 1]
    assert reader.handle(HttpRequest("GET", "/novels/novel-1")).body["status"] == "published"

    # A failure while publishing leaves neither the novel nor the chapter changed.
    owner.handle(HttpRequest("POST", path + "/unpublish"))
    SqlAlchemyNovelRepository(sessions).save(_novel(NOVEL))
    monkeypatch.setattr(SqlAlchemyChapterRepository, "save", lambda self, chapter: (_ for _ in ()).throw(RuntimeError("boom")))
    with pytest.raises(RuntimeError):
        owner.handle(HttpRequest("POST", path + "/publish"))
    monkeypatch.undo()
    assert SqlAlchemyNovelRepository(sessions).get(NOVEL).status is NovelStatus.DRAFT

    deleted = owner.handle(HttpRequest("DELETE", "/manuscripts/novel-1"))
    assert deleted.status_code == 204
    assert content.get_latest(NOVEL, ChapterId(first["chapterId"])) is None
    with sessions() as session:
        assert session.scalar(select(func.count()).select_from(ChapterRow)) == 0


def test_reader_get_of_a_legacy_chapter_issues_no_writes(engine: Engine, sessions: TransactionalSessions) -> None:
    from sqlalchemy import event

    novels = SqlAlchemyNovelRepository(sessions)
    novels.save(_novel(NOVEL, status=NovelStatus.PUBLISHED))
    chapters = SqlAlchemyChapterRepository(sessions)
    chapters.save(Chapter(NOVEL, ChapterId("legacy"), "Old", 1, ChapterStatus.PUBLISHED, published_at="2026-01-01"))
    content = InMemoryContentStorage()
    content.save(ChapterContent(NOVEL, ChapterId("legacy"), 1, "Old text", "2026-01-01", UserId("author-1")))
    reader = HttpApplication(
        _Authenticator(UserContext(UserId("reader-1"), frozenset({"ROLE_USER"}))),
        build_mysql_http_strategies(sessions, content_storage=content, cover_storage=InMemoryCoverImageStorage()),
    )
    owner = HttpApplication(
        _Authenticator(UserContext(UserId("author-1"), frozenset({"ROLE_EDITOR"}))),
        build_mysql_http_strategies(sessions, content_storage=content, cover_storage=InMemoryCoverImageStorage()),
    )
    statements: list[str] = []

    def record(conn: Any, cursor: Any, statement: str, *args: Any) -> None:
        statements.append(statement.split()[0].upper())

    event.listen(engine, "before_cursor_execute", record)
    try:
        response = reader.handle(HttpRequest("GET", "/novels/novel-1/chapters/legacy"))
        owner.handle(HttpRequest("GET", "/manuscripts/novel-1/chapters"))
        owner.handle(HttpRequest("GET", "/manuscripts/novel-1/chapters/legacy"))
    finally:
        event.remove(engine, "before_cursor_execute", record)

    assert response.status_code == 200
    assert (response.body["version"], response.body["body"]) == (1, "Old text")
    assert not {"UPDATE", "INSERT", "DELETE"} & set(statements)
    assert chapters.get(NOVEL, ChapterId("legacy")).needs_reconciliation


def test_local_startup_backfills_legacy_chapter_versions(
    database_url: str, tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from albedo_novels_infrastructure import composition
    from albedo_novels_infrastructure.persistence.file_content_storage import FileContentStorage

    initialize_database_schema(database_url)
    engine = create_engine(database_url)
    plain = sessionmaker(bind=engine, expire_on_commit=False)
    SqlAlchemyNovelRepository(plain).save(_novel(NOVEL, status=NovelStatus.PUBLISHED))
    SqlAlchemyChapterRepository(plain).save(Chapter(NOVEL, ChapterId("legacy"), "Old", 1, ChapterStatus.PUBLISHED))
    FileContentStorage(tmp_path / "content").save(
        ChapterContent(NOVEL, ChapterId("legacy"), 1, "Old text", "2026-01-01", UserId("author-1"))
    )
    monkeypatch.setenv("NOVELS_DB_URL", database_url)
    monkeypatch.setenv("NOVELS_CHAPTER_CONTENT_DIR", str(tmp_path / "content"))
    composition._mysql_session_factory.cache_clear()
    try:
        assert composition.prepare_local_database(database_url) == 1
        assert composition.prepare_local_database(database_url) == 0
    finally:
        composition._mysql_session_factory.cache_clear()
    stored = SqlAlchemyChapterRepository(plain).get(NOVEL, ChapterId("legacy"))
    assert (stored.latest_version, stored.published_version, stored.word_count) == (1, 1, 2)
    engine.dispose()
