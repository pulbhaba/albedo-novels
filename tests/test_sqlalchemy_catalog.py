"""The SQL catalog, summaries, and metadata storage match the in-memory semantics."""
from __future__ import annotations

import dataclasses

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from albedo_novels_core.application import CreateNovelCommand, ListNovelsQuery, NovelUseCases, PortBackedNovelQueries
from albedo_novels_core.domain.catalog import CatalogQuery, CatalogSort
from albedo_novels_core.domain.models import CompletionStatus, NovelId, UserContext, UserId
from albedo_novels_infrastructure.persistence.in_memory import (
    InMemoryChapterRepository,
    InMemoryLibraryRepository,
    InMemoryNovelRepository,
)
from albedo_novels_infrastructure.persistence.migrations import run_migrations
from albedo_novels_infrastructure.persistence.sqlalchemy import (
    SqlAlchemyChapterRepository,
    SqlAlchemyGenreRepository,
    SqlAlchemyLibraryRepository,
    SqlAlchemyNovelQueries,
    SqlAlchemyNovelRepository,
)

from catalog_fixtures import CATALOG_CASES, catalog_chapters, catalog_favorites, catalog_novels, list_query


READER = UserContext(UserId("reader-1"), frozenset({"ROLE_USER"}))


class _Ids:
    def new_id(self) -> str:
        return "unused"


class _Clock:
    def utcnow_iso(self) -> str:
        return "2026-09-01T00:00:00+00:00"


@pytest.fixture(scope="module")
def sql_world(tmp_path_factory):
    engine = create_engine(f"sqlite:///{tmp_path_factory.mktemp('catalog') / 'novels.db'}")
    run_migrations(engine)
    sessions = sessionmaker(bind=engine, expire_on_commit=False)
    novels = SqlAlchemyNovelRepository(sessions)
    chapters = SqlAlchemyChapterRepository(sessions)
    library = SqlAlchemyLibraryRepository(sessions)
    for novel in catalog_novels():
        novels.save(novel)
    for chapter in catalog_chapters():
        chapters.save(chapter)
    for entry in catalog_favorites():
        library.save(entry)
    use_cases = NovelUseCases(
        novels, library, _Ids(), _Clock(), chapters=chapters,
        queries=SqlAlchemyNovelQueries(sessions), genres=SqlAlchemyGenreRepository(sessions),
    )
    yield engine, sessions, use_cases
    engine.dispose()


def _memory_queries() -> PortBackedNovelQueries:
    return PortBackedNovelQueries(
        InMemoryNovelRepository(catalog_novels()),
        InMemoryChapterRepository(catalog_chapters()),
        InMemoryLibraryRepository(catalog_favorites()),
    )


@pytest.mark.parametrize(("params", "expected", "total"), CATALOG_CASES)
def test_sql_catalog_matches_the_expected_and_in_memory_results(sql_world, params, expected, total) -> None:
    _, _, use_cases = sql_world

    page = use_cases.list_novels(READER, list_query(params))

    assert [item.novel.id for item in page.items] == expected
    assert page.total == total


def test_sql_and_in_memory_summaries_are_identical(sql_world) -> None:
    _, sessions, _ = sql_world
    ids = [novel.id for novel in catalog_novels()] + [NovelId("missing")]

    assert SqlAlchemyNovelQueries(sessions).summaries(ids) == _memory_queries().summaries(ids)


@pytest.mark.parametrize("sort", list(CatalogSort))
def test_sql_and_in_memory_catalog_pages_are_identical(sql_world, sort: CatalogSort) -> None:
    _, sessions, _ = sql_world
    query = CatalogQuery(sort=sort, limit=100, offset=0)

    assert SqlAlchemyNovelQueries(sessions).search_catalog(query) == _memory_queries().search_catalog(query)


def test_catalog_page_uses_a_fixed_number_of_queries(sql_world) -> None:
    engine, sessions, _ = sql_world
    statements: list[str] = []

    def record(_connection, _cursor, statement, *_args) -> None:
        if statement.lstrip().upper().startswith("SELECT"):
            statements.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    try:
        page = SqlAlchemyNovelQueries(sessions).search_catalog(CatalogQuery(limit=100))
    finally:
        event.remove(engine, "before_cursor_execute", record)

    assert len(page.items) == 5
    # Count, page with figures, genres, tags: independent of the page size.
    assert len(statements) == 4


def test_sql_repository_round_trips_metadata_in_order(sql_world) -> None:
    _, sessions, _ = sql_world
    novels = SqlAlchemyNovelRepository(sessions)
    original = novels.get(NovelId("n-dragon"))
    assert original is not None
    assert original.genres == ("fantasy", "adventure")
    assert original.tags == ("dragons", "slow burn")

    changed = dataclasses.replace(
        original,
        id=NovelId("n-copy"),
        genres=("mystery", "fantasy"),
        tags=("b", "a"),
        completion_status=CompletionStatus.HIATUS,
        cover_url="https://covers.example/copy.png",
    )
    novels.save(changed)
    novels.save(dataclasses.replace(changed, tags=("a",)))

    stored = novels.get(NovelId("n-copy"))
    assert stored == dataclasses.replace(changed, tags=("a",))
    listed = {novel.id: novel for novel in novels.list_by_author(original.author_id)}
    assert listed[NovelId("n-copy")] == stored
    assert listed[NovelId("n-dragon")] == original


def test_sql_list_manuscripts_reports_draft_counts(sql_world) -> None:
    _, _, use_cases = sql_world
    author = UserContext(UserId("n-dragon-writer"), frozenset({"ROLE_EDITOR"}))

    page = use_cases.list_manuscripts(author, ListNovelsQuery())

    dragon = next(item for item in page.items if item.novel.id == "n-dragon")
    assert dragon.stats.chapter_count == 3
    assert dragon.stats.draft_chapter_count == 1
    assert dragon.stats.favorite_count == 3


@pytest.mark.parametrize("claim", ["x" * 300, "Ash \u202eelaV", "Ash Vale"])
def test_sql_create_stores_only_a_safe_pen_name(tmp_path, claim: str) -> None:
    engine = create_engine(f"sqlite:///{tmp_path / 'names.db'}")
    run_migrations(engine)
    sessions = sessionmaker(bind=engine, expire_on_commit=False)
    use_cases = NovelUseCases(
        SqlAlchemyNovelRepository(sessions), SqlAlchemyLibraryRepository(sessions), _Ids(), _Clock(),
        chapters=SqlAlchemyChapterRepository(sessions), queries=SqlAlchemyNovelQueries(sessions),
        genres=SqlAlchemyGenreRepository(sessions),
    )
    editor = UserContext(UserId("author-1"), frozenset({"ROLE_EDITOR"}), {"name": claim})
    try:
        created = use_cases.create_novel(editor, CreateNovelCommand("Title", editor.user_id))
        stored = SqlAlchemyNovelRepository(sessions).get(created.novel.id)
    finally:
        engine.dispose()

    assert stored.author_name == ("Ash Vale" if claim == "Ash Vale" else "author-1")
