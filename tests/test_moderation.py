"""Administration use cases: takedowns, their effect on readers and authors, and genres.

Each test runs on the in-memory adapters (reference semantics) and on
SQLite. Set ``NOVELS_TEST_MYSQL_URL`` (a MySQL URL whose database may be
dropped and recreated) to run them against MySQL as well.
"""
from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
import os
from typing import Any

import pytest
from sqlalchemy import create_engine, event, inspect
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import sessionmaker

from albedo_novels_core.application import (
    ChapterContentUseCases,
    ChapterMetadataUseCases,
    ConflictError,
    CreateNovelCommand,
    DuplicateGenreError,
    ForbiddenError,
    ListNovelsQuery,
    ModerationNovelsQuery,
    ModerationUseCases,
    NotFoundError,
    NovelUseCases,
    SaveDraftCommand,
    SaveProgressCommand,
    StaticGenreRepository,
    UpdateNovelCommand,
    ValidationError,
)
from albedo_novels_core.domain.metadata import DEFAULT_GENRES
from albedo_novels_core.domain.models import (
    ChapterId,
    Genre,
    ModerationState,
    NovelId,
    UserContext,
    UserId,
)
from albedo_novels_infrastructure.persistence.in_memory import (
    InMemoryChapterRepository,
    InMemoryContentStorage,
    InMemoryLibraryRepository,
    InMemoryNovelRepository,
    InMemoryReadingProgressRepository,
)
from albedo_novels_infrastructure.persistence.sqlalchemy import (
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


ADMIN = UserContext(UserId("admin-1"), frozenset({"ROLE_ADMIN"}))
AUTHOR = UserContext(UserId("author-1"), frozenset({"ROLE_EDITOR"}), {"name": "Ash Vale"})
OTHER_AUTHOR = UserContext(UserId("author-2"), frozenset({"ROLE_EDITOR"}), {"name": "Bryn Holt"})
READER = UserContext(UserId("reader-1"), frozenset({"ROLE_USER"}))
NON_ADMINS = (
    READER,
    AUTHOR,
    UserContext(UserId("both"), frozenset({"ROLE_USER", "ROLE_EDITOR"})),
    UserContext(UserId("nobody"), frozenset()),
)

BACKENDS = ["memory", "sqlite"] + (["mysql"] if os.getenv("NOVELS_TEST_MYSQL_URL") else [])


class _Ids:
    def __init__(self) -> None:
        self._next = 0

    def new_id(self) -> str:
        self._next += 1
        return f"id-{self._next:03d}"


class _Clock:
    def __init__(self) -> None:
        self._tick = 0

    def utcnow_iso(self) -> str:
        self._tick += 1
        return f"2026-12-20T00:00:{self._tick:02d}+00:00"


@dataclass
class World:
    novels: Any
    chapters: Any
    library: Any
    progress: Any
    genres: Any
    novel_use_cases: NovelUseCases
    content_use_cases: ChapterContentUseCases
    chapter_use_cases: ChapterMetadataUseCases
    moderation: ModerationUseCases
    engine: Engine | None = None

    def published_novel(self, title: str, author: UserContext = AUTHOR, chapters: int = 1) -> tuple[NovelId, list[ChapterId]]:
        novel = self.novel_use_cases.create_novel(author, CreateNovelCommand(title=title, author_id=author.user_id)).novel
        ids = []
        for index in range(chapters):
            chapter = self.chapter_use_cases.create_chapter(author, novel.id, f"{title} {index + 1}", f"Words of {title} {index + 1}")
            self.chapter_use_cases.publish_chapter(author, novel.id, chapter.chapter_id)
            ids.append(chapter.chapter_id)
        return novel.id, ids


def _memory_world() -> World:
    novels = InMemoryNovelRepository()
    chapters = InMemoryChapterRepository()
    library = InMemoryLibraryRepository()
    progress = InMemoryReadingProgressRepository()
    genres = StaticGenreRepository(DEFAULT_GENRES)
    return _world(novels, chapters, library, progress, genres, None, None, None, None)


def _sql_world(engine: Engine) -> World:
    sessions = TransactionalSessions(sessionmaker(bind=engine, expire_on_commit=False))
    return _world(
        SqlAlchemyNovelRepository(sessions),
        SqlAlchemyChapterRepository(sessions),
        SqlAlchemyLibraryRepository(sessions),
        SqlAlchemyReadingProgressRepository(sessions),
        SqlAlchemyGenreRepository(sessions),
        SqlAlchemyNovelQueries(sessions),
        SqlAlchemyReadingQueries(sessions),
        sessions,
        engine,
    )


def _world(novels, chapters, library, progress, genres, queries, reading, uow, engine) -> World:  # noqa: ANN001
    content = InMemoryContentStorage()
    clock = _Clock()
    return World(
        novels=novels,
        chapters=chapters,
        library=library,
        progress=progress,
        genres=genres,
        novel_use_cases=NovelUseCases(
            novels, library, _Ids(), clock, chapters=chapters, queries=queries, genres=genres,
            content=content, uow=uow, progress=progress, reading=reading,
        ),
        content_use_cases=ChapterContentUseCases(novels, content, clock, chapters=chapters, uow=uow),
        chapter_use_cases=ChapterMetadataUseCases(
            novels, chapters, _Ids(), content=content, clock=clock, uow=uow, progress=progress,
        ),
        moderation=ModerationUseCases(novels, chapters, content, clock, queries=queries, genres=genres, library=library),
        engine=engine,
    )


@pytest.fixture(params=BACKENDS)
def world(request: pytest.FixtureRequest, tmp_path) -> Iterator[World]:
    if request.param == "memory":
        yield _memory_world()
        return
    if request.param == "sqlite":
        url = f"sqlite:///{tmp_path / 'moderation.db'}"
    else:
        parsed = make_url(os.environ["NOVELS_TEST_MYSQL_URL"])
        server = create_engine(parsed.set(database="mysql"))
        with server.begin() as connection:
            connection.exec_driver_sql(f"DROP DATABASE IF EXISTS `{parsed.database}`")
        server.dispose()
        url = parsed.render_as_string(hide_password=False)
    initialize_database_schema(url)
    engine = create_engine(url)
    try:
        yield _sql_world(engine)
    finally:
        engine.dispose()


def test_every_moderation_operation_requires_the_admin_role(world: World) -> None:
    novel_id, (chapter_id,) = world.published_novel("Glass")
    operations = (
        lambda user: world.moderation.list_novels(user, ModerationNovelsQuery()),
        lambda user: world.moderation.get_novel(user, novel_id),
        lambda user: world.moderation.get_chapter(user, novel_id, chapter_id),
        lambda user: world.moderation.take_down(user, novel_id, "Spam"),
        lambda user: world.moderation.restore(user, novel_id),
        lambda user: world.moderation.list_genres(user),
        lambda user: world.moderation.create_genre(user, "space", "Space"),
        lambda user: world.moderation.update_genre(user, "fantasy", "Other"),
        world.moderation.authorize,
    )
    for user in NON_ADMINS:
        for operation in operations:
            with pytest.raises(ForbiddenError):
                operation(user)
    assert not world.novels.get(novel_id).is_taken_down
    assert world.genres.get("space") is None

    # The administrator role grants nothing outside administration.
    with pytest.raises(ForbiddenError):
        world.novel_use_cases.list_novels(ADMIN, ListNovelsQuery())
    with pytest.raises(ForbiddenError):
        world.novel_use_cases.list_manuscripts(ADMIN, ListNovelsQuery())
    with pytest.raises(ForbiddenError):
        world.content_use_cases.get_draft(ADMIN, novel_id, chapter_id)


def test_admin_list_holds_ever_published_novels_with_search_and_state(world: World) -> None:
    glass, _ = world.published_novel("The Glass Compass")
    salt, _ = world.published_novel("Saltwater Letters", OTHER_AUTHOR)
    draft = world.novel_use_cases.create_novel(AUTHOR, CreateNovelCommand(title="Glass Draft", author_id=AUTHOR.user_id)).novel
    emptied, (only,) = world.published_novel("Emptied")
    world.chapter_use_cases.unpublish_chapter(AUTHOR, emptied, only)
    world.moderation.take_down(ADMIN, salt, "Spam")

    def ids(**fields: Any) -> tuple[list[str], int]:
        page = world.moderation.list_novels(ADMIN, ModerationNovelsQuery(**fields))
        return [item.novel.id for item in page.items], page.total

    # Newest update first; the emptied novel was published once, so it stays listed.
    everything, total = ids()
    assert set(everything) == {glass, salt, emptied} and total == 3
    assert draft.id not in everything
    assert ids(text="glass") == ([glass], 1)
    assert ids(text="BRYN") == ([salt], 1)
    assert ids(text="author-2") == ([salt], 1)
    assert ids(text=str(glass)) == ([glass], 1)
    assert ids(text="%") == ([], 0)
    assert ids(state=ModerationState.TAKEN_DOWN) == ([salt], 1)
    assert sorted(ids(state=ModerationState.PUBLISHED)[0]) == sorted([glass, emptied])
    first, total = ids(limit=1, offset=0)
    second, _ = ids(limit=1, offset=1)
    assert total == 3 and first + second == everything[:2]

    taken_down = next(
        item for item in world.moderation.list_novels(ADMIN, ModerationNovelsQuery()).items if item.novel.id == salt
    )
    assert (taken_down.novel.moderation.reason, taken_down.novel.moderation.actor_id) == ("Spam", "admin-1")
    assert taken_down.stats.published_chapter_count == 1


def test_takedown_hides_the_novel_from_readers_and_keeps_its_rows(world: World) -> None:
    novel_id, (first, second) = world.published_novel("Glass", chapters=2)
    other, _ = world.published_novel("Salt", OTHER_AUTHOR)
    readers = world.novel_use_cases
    readers.add_favorite(READER, novel_id)
    readers.add_favorite(READER, other)
    readers.save_progress(READER, novel_id, SaveProgressCommand(chapter_id=first, position=0.5))

    taken_down = world.moderation.take_down(ADMIN, novel_id, "  Plagiarism ")

    assert (taken_down.novel.moderation.state, taken_down.novel.moderation.reason) == (ModerationState.TAKEN_DOWN, "Plagiarism")
    assert [item.novel.id for item in readers.list_novels(READER, ListNovelsQuery()).items] == [other]
    for operation in (
        lambda: readers.get_novel_detail(READER, novel_id),
        lambda: readers.get_progress(READER, novel_id),
        lambda: readers.save_progress(READER, novel_id, SaveProgressCommand(chapter_id=second)),
        lambda: readers.add_favorite(READER, novel_id),
        lambda: world.chapter_use_cases.list_chapters(READER, novel_id),
        lambda: world.content_use_cases.get_published(READER, novel_id, first),
    ):
        with pytest.raises(NotFoundError):
            operation()
    assert [item.novel.id for item in readers.list_library(READER)] == [other]
    # Rows stay: favorites, progress, chapters, and the novel itself.
    assert world.library.contains(READER.user_id, novel_id)
    assert world.progress.get(READER.user_id, novel_id).chapter_id == first
    assert len(world.chapters.list_by_novel(novel_id)) == 2

    restored = world.moderation.restore(ADMIN, novel_id)

    assert (restored.novel.moderation.state, restored.novel.moderation.reason) == (ModerationState.PUBLISHED, None)
    assert restored.novel.moderation.actor_id == "admin-1"
    library = readers.list_library(READER)
    assert {item.novel.id for item in library} == {novel_id, other}
    item = next(entry for entry in library if entry.novel.id == novel_id)
    assert (item.reading.progress.chapter_number, item.reading.unread_chapter_count) == (1, 1)
    assert world.content_use_cases.get_published(READER, novel_id, second).number == 2


def test_repeat_takedown_replaces_the_reason_and_restore_is_idempotent(world: World) -> None:
    novel_id, _ = world.published_novel("Glass")
    first = world.moderation.take_down(ADMIN, novel_id, "Spam").novel.moderation
    other_admin = UserContext(UserId("admin-2"), frozenset({"ROLE_ADMIN"}))
    second = world.moderation.take_down(other_admin, novel_id, "Hate speech").novel.moderation

    assert (second.reason, second.actor_id) == ("Hate speech", "admin-2")
    assert second.at > first.at
    restored = world.moderation.restore(ADMIN, novel_id).novel.moderation
    assert world.moderation.restore(other_admin, novel_id).novel.moderation == restored
    assert world.novels.get(novel_id).moderation == restored


def test_takedown_rejects_invalid_reasons_and_unpublished_novels(world: World) -> None:
    novel_id, _ = world.published_novel("Glass")
    for reason in (None, "", "   ", 5, "x" * 501, "a\u202eb"):
        with pytest.raises(ValidationError) as error:
            world.moderation.take_down(ADMIN, novel_id, reason)
        assert error.value.field == "reason"
    assert world.moderation.take_down(ADMIN, novel_id, "x" * 500).novel.moderation.reason == "x" * 500

    draft = world.novel_use_cases.create_novel(AUTHOR, CreateNovelCommand(title="Draft", author_id=AUTHOR.user_id)).novel
    for operation in (
        lambda: world.moderation.take_down(ADMIN, draft.id, "Spam"),
        lambda: world.moderation.restore(ADMIN, draft.id),
        lambda: world.moderation.get_novel(ADMIN, draft.id),
        lambda: world.moderation.take_down(ADMIN, NovelId("missing"), "Spam"),
    ):
        with pytest.raises(NotFoundError):
            operation()
    assert not world.novels.get(draft.id).is_taken_down


def test_author_edits_never_undo_a_takedown_and_publishing_waits_for_restore(world: World) -> None:
    novel_id, (published,) = world.published_novel("Glass")
    draft = world.chapter_use_cases.create_chapter(AUTHOR, novel_id, "Next", "More words")
    stale = world.novels.get(novel_id)

    world.moderation.take_down(ADMIN, novel_id, "Spam")
    world.novels.save(stale)
    updated = world.novel_use_cases.update_manuscript(AUTHOR, novel_id, UpdateNovelCommand(synopsis="Edited"))
    world.content_use_cases.save_draft(AUTHOR, novel_id, published, SaveDraftCommand(body="Changed words"))

    assert updated.novel.is_taken_down and updated.novel.synopsis == "Edited"
    assert world.novel_use_cases.get_manuscript(AUTHOR, novel_id).novel.moderation.reason == "Spam"
    for chapter_id in (draft.chapter_id, published):
        with pytest.raises(ConflictError, match="taken down"):
            world.chapter_use_cases.publish_chapter(AUTHOR, novel_id, chapter_id)
    assert not world.chapters.get(novel_id, draft.chapter_id).is_published
    assert world.chapters.get(novel_id, published).has_unpublished_changes
    world.chapter_use_cases.unpublish_chapter(AUTHOR, novel_id, published)

    world.moderation.restore(ADMIN, novel_id)
    assert world.chapter_use_cases.publish_chapter(AUTHOR, novel_id, draft.chapter_id).is_published


def test_admins_see_published_chapters_and_bodies_only(world: World) -> None:
    novel_id, (first, second) = world.published_novel("Glass", chapters=2)
    draft = world.chapter_use_cases.create_chapter(AUTHOR, novel_id, "Secret", "Hidden words")
    world.content_use_cases.save_draft(AUTHOR, novel_id, first, SaveDraftCommand(body="Unpublished edit"))
    world.chapter_use_cases.reorder_chapters(AUTHOR, novel_id, [second, draft.chapter_id, first])
    world.moderation.take_down(ADMIN, novel_id, "Review")

    detail = world.moderation.get_novel(ADMIN, novel_id)
    chapter = world.moderation.get_chapter(ADMIN, novel_id, first)

    assert [(item.number, item.chapter_id) for item in detail.chapters] == [(1, second), (2, first)]
    assert (chapter.content.body, chapter.number, chapter.previous_chapter_id) == ("Words of Glass 1", 2, second)
    for chapter_id in (draft.chapter_id, ChapterId("missing")):
        with pytest.raises(NotFoundError):
            world.moderation.get_chapter(ADMIN, novel_id, chapter_id)


def test_genre_administration(world: World) -> None:
    novel_id, _ = world.published_novel("Glass")
    world.novel_use_cases.update_manuscript(AUTHOR, novel_id, UpdateNovelCommand(genres=("fantasy", "romance")))

    listed = world.moderation.list_genres(ADMIN)
    assert [item.genre.slug for item in listed] == [genre.slug for genre in DEFAULT_GENRES]
    counts = {item.genre.slug: item.novel_count for item in listed}
    assert (counts["fantasy"], counts["romance"], counts["mystery"]) == (1, 1, 0)

    created = world.moderation.create_genre(ADMIN, "space-opera", " Space  Opera ")
    long_slug = "a" * 40
    world.moderation.create_genre(ADMIN, long_slug, "Long")
    assert (created.genre, created.novel_count) == (Genre("space-opera", "Space Opera"), 0)
    assert [item.genre.slug for item in world.moderation.list_genres(ADMIN)][-2:] == ["space-opera", long_slug]
    with pytest.raises(DuplicateGenreError):
        world.moderation.create_genre(ADMIN, "space-opera", "Again")
    for slug, name, field in (
        ("Space", "x", "slug"), ("space opera", "x", "slug"), ("a" * 41, "x", "slug"), (None, "x", "slug"),
        ("ok", "", "name"), ("ok", "x" * 61, "name"), ("ok", "Bad\x00", "name"), ("ok", None, "name"),
    ):
        with pytest.raises(ValidationError) as error:
            world.moderation.create_genre(ADMIN, slug, name)
        assert error.value.field == field

    world.novel_use_cases.update_manuscript(AUTHOR, novel_id, UpdateNovelCommand(genres=("space-opera", long_slug)))
    renamed = world.moderation.update_genre(ADMIN, "space-opera", name="Space Saga")
    retired = world.moderation.update_genre(ADMIN, "space-opera", retired=True)
    assert (renamed.genre.name, renamed.novel_count) == ("Space Saga", 1)
    assert (retired.genre.name, retired.genre.retired) == ("Space Saga", True)
    with pytest.raises(NotFoundError):
        world.moderation.update_genre(ADMIN, "missing", name="x")

    # Retired: hidden from the public list, refused for new assignment, kept by its novel.
    assert "space-opera" not in [genre.slug for genre in world.novel_use_cases.list_genres(READER)]
    with pytest.raises(ValidationError):
        world.novel_use_cases.create_novel(
            AUTHOR, CreateNovelCommand(title="New", author_id=AUTHOR.user_id, genres=("space-opera",))
        )
    other = world.novel_use_cases.create_novel(AUTHOR, CreateNovelCommand(title="Other", author_id=AUTHOR.user_id)).novel
    with pytest.raises(ValidationError):
        world.novel_use_cases.update_manuscript(AUTHOR, other.id, UpdateNovelCommand(genres=("space-opera",)))
    kept = world.novel_use_cases.update_manuscript(AUTHOR, novel_id, UpdateNovelCommand(genres=("space-opera",), title="Kept"))
    assert kept.novel.genres == ("space-opera",)
    page = world.novel_use_cases.list_novels(READER, ListNovelsQuery(genre="space-opera"))
    assert [item.novel.id for item in page.items] == [novel_id]

    world.moderation.update_genre(ADMIN, "space-opera", retired=False)
    assert "space-opera" in [genre.slug for genre in world.novel_use_cases.list_genres(READER)]


def test_sinhala_joiners_are_stored_in_reasons_and_genre_names(world: World) -> None:
    sri = "ශ්\u200dරී ලංකා"
    novel_id, _ = world.published_novel("Glass")

    assert world.moderation.take_down(ADMIN, novel_id, sri).novel.moderation.reason == sri
    assert world.novels.get(novel_id).moderation.reason == sri
    assert world.moderation.create_genre(ADMIN, "sri-lanka", sri).genre.name == sri
    assert next(item.genre.name for item in world.moderation.list_genres(ADMIN) if item.genre.slug == "sri-lanka") == sri
    for operation in (
        lambda: world.moderation.take_down(ADMIN, novel_id, "\u200dශ්රී"),
        lambda: world.moderation.create_genre(ADMIN, "joined", "ශ්\u200d\u202eරී"),
    ):
        with pytest.raises(ValidationError):
            operation()


def test_admin_reads_issue_no_writes(world: World) -> None:
    if world.engine is None:
        pytest.skip("SQL statement recording only")
    novel_id, (chapter_id,) = world.published_novel("Glass")
    world.novel_use_cases.add_favorite(READER, novel_id)
    world.moderation.take_down(ADMIN, novel_id, "Spam")
    statements: list[str] = []

    def record(conn: Any, cursor: Any, statement: str, *args: Any) -> None:
        statements.append(statement.split()[0].upper())

    event.listen(world.engine, "before_cursor_execute", record)
    try:
        world.moderation.list_novels(ADMIN, ModerationNovelsQuery(text="glass"))
        world.moderation.get_novel(ADMIN, novel_id)
        world.moderation.get_chapter(ADMIN, novel_id, chapter_id)
        world.moderation.list_genres(ADMIN)
        world.novel_use_cases.list_library(READER)
        world.novel_use_cases.get_manuscript(AUTHOR, novel_id)
        with pytest.raises(NotFoundError):
            world.novel_use_cases.get_novel_detail(READER, novel_id)
    finally:
        event.remove(world.engine, "before_cursor_execute", record)

    assert statements
    assert not {"UPDATE", "INSERT", "DELETE"} & set(statements)


def test_genre_slugs_take_forty_characters_with_the_foreign_key_kept(world: World) -> None:
    if world.engine is None:
        pytest.skip("SQL schema only")
    slug = "b" * 40
    world.moderation.create_genre(ADMIN, slug, "Forty")
    novel_id, _ = world.published_novel("Glass")
    world.novel_use_cases.update_manuscript(AUTHOR, novel_id, UpdateNovelCommand(genres=(slug,)))

    assert world.novels.get(novel_id).genres == (slug,)
    foreign_keys = inspect(world.engine).get_foreign_keys("novel_genres")
    assert any(key["referred_table"] == "genres" and key["constrained_columns"] == ["genre_slug"] for key in foreign_keys)


def _separate_moderation(world: World) -> ModerationUseCases:
    """Administration use cases with their own sessions, so their writes commit on their own."""
    if world.engine is None:
        return world.moderation
    sessions = TransactionalSessions(sessionmaker(bind=world.engine, expire_on_commit=False))
    return ModerationUseCases(
        SqlAlchemyNovelRepository(sessions),
        SqlAlchemyChapterRepository(sessions),
        InMemoryContentStorage(),
        _Clock(),
        queries=SqlAlchemyNovelQueries(sessions),
        genres=SqlAlchemyGenreRepository(sessions),
    )


def test_a_takedown_committed_before_the_publish_lock_blocks_the_publish(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    novel_id, _ = world.published_novel("Glass")
    chapter = world.chapter_use_cases.create_chapter(AUTHOR, novel_id, "Next", "More words")
    administrator = _separate_moderation(world)
    original_get = world.novels.get
    locked_reads: list[NovelId] = []

    def get(requested: NovelId, for_update: bool = False):  # noqa: ANN202
        # The takedown commits after the publish's ownership check and just
        # before the publish takes the novel row lock.
        if for_update and not locked_reads:
            administrator.take_down(ADMIN, novel_id, "Spam")
        if for_update:
            locked_reads.append(requested)
        return original_get(requested, for_update=for_update)

    monkeypatch.setattr(world.novels, "get", get)

    with pytest.raises(ConflictError, match="taken down"):
        world.chapter_use_cases.publish_chapter(AUTHOR, novel_id, chapter.chapter_id)
    assert locked_reads == [novel_id]
    assert not world.chapters.get(novel_id, chapter.chapter_id).is_published
    assert world.novels.get(novel_id).moderation.reason == "Spam"


def test_a_publish_waits_for_a_concurrent_takedown_on_mysql(world: World) -> None:
    if world.engine is None or world.engine.dialect.name != "mysql":
        pytest.skip("row locks are MySQL only")
    import threading
    import time

    novel_id, _ = world.published_novel("Glass")
    chapter = world.chapter_use_cases.create_chapter(AUTHOR, novel_id, "Next", "More words")
    locked = threading.Event()

    def take_down_slowly() -> None:
        # An administrator transaction holds the novel row lock while the publish starts.
        with world.engine.begin() as connection:
            connection.exec_driver_sql("SELECT id FROM novels WHERE id = %s FOR UPDATE", (novel_id,))
            locked.set()
            time.sleep(1.0)
            connection.exec_driver_sql(
                "UPDATE novels SET moderation_state = 'taken_down', moderation_reason = 'Spam',"
                " moderated_by = 'admin-1', moderated_at = '2026-12-20T00:00:00+00:00' WHERE id = %s",
                (novel_id,),
            )

    administrator = threading.Thread(target=take_down_slowly)
    administrator.start()
    assert locked.wait(10)
    started = time.monotonic()
    try:
        with pytest.raises(ConflictError, match="taken down"):
            world.chapter_use_cases.publish_chapter(AUTHOR, novel_id, chapter.chapter_id)
    finally:
        administrator.join()
    assert time.monotonic() - started >= 0.5
    assert not world.chapters.get(novel_id, chapter.chapter_id).is_published
