from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timezone
from functools import lru_cache
import os
from uuid import uuid4

from albedo_novels_core.application import (
    ChapterContentUseCases,
    ChapterMetadataUseCases,
    ModerationUseCases,
    NovelUseCases,
    StaticGenreRepository,
    backfill_chapter_versions,
    backfill_published_word_counts,
)
from albedo_novels_core.application.ports import ContentStoragePort
from albedo_novels_core.domain.metadata import DEFAULT_GENRES
from albedo_novels_infrastructure.aws.s3_content_storage import S3ContentStorage
from albedo_novels_infrastructure.http.application import RequestStrategy
from albedo_novels_infrastructure.http.strategies import build_strategies
from albedo_novels_infrastructure.persistence.file_content_storage import FileContentStorage
from albedo_novels_infrastructure.persistence.in_memory import (
    InMemoryLibraryRepository,
    InMemoryReadingProgressRepository,
)
from albedo_novels_infrastructure.persistence.seeded_novel_dao import dao_test, seeded_chapters, seeded_content
from albedo_novels_infrastructure.persistence.sqlalchemy import (
    SessionFactory,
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


_LOCAL_LIBRARY = InMemoryLibraryRepository()
_LOCAL_CONTENT = seeded_content()
_LOCAL_NOVELS = dao_test()
_LOCAL_CHAPTERS = seeded_chapters()
_LOCAL_PROGRESS = InMemoryReadingProgressRepository()
_LOCAL_GENRES = StaticGenreRepository(DEFAULT_GENRES)
DEFAULT_NOVELS_DB_URL = "mysql+mysqlconnector://root:test_pass@localhost:3306/novels"


def configured_database_url(environment: Mapping[str, str] | None = None) -> str | None:
    """Return the configured novels database URL, or None for in-memory mode."""
    values = os.environ if environment is None else environment
    database_url = values.get("NOVELS_DB_URL", "").strip()
    return database_url or None


def build_use_cases(content_storage: ContentStoragePort | None = None) -> NovelUseCases:
    return NovelUseCases(
        novels=_LOCAL_NOVELS,
        library=_LOCAL_LIBRARY,
        ids=UuidIdGenerator(),
        clock=SystemClock(),
        chapters=_LOCAL_CHAPTERS,
        content=content_storage if content_storage is not None else _local_content_storage(),
        progress=_LOCAL_PROGRESS,
        genres=_LOCAL_GENRES,
    )


def build_moderation_use_cases(content_storage: ContentStoragePort | None = None) -> ModerationUseCases:
    return ModerationUseCases(
        novels=_LOCAL_NOVELS,
        chapters=_LOCAL_CHAPTERS,
        content=content_storage if content_storage is not None else _local_content_storage(),
        clock=SystemClock(),
        library=_LOCAL_LIBRARY,
        genres=_LOCAL_GENRES,
    )


def build_content_use_cases(content_storage: ContentStoragePort | None = None) -> ChapterContentUseCases:
    return ChapterContentUseCases(
        novels=_LOCAL_NOVELS,
        content=content_storage if content_storage is not None else _local_content_storage(),
        clock=SystemClock(),
        chapters=_LOCAL_CHAPTERS,
    )


def build_chapter_metadata_use_cases(
    content_storage: ContentStoragePort | None = None,
) -> ChapterMetadataUseCases:
    return ChapterMetadataUseCases(
        novels=_LOCAL_NOVELS,
        chapters=_LOCAL_CHAPTERS,
        ids=UuidIdGenerator(),
        content=content_storage if content_storage is not None else _local_content_storage(),
        clock=SystemClock(),
        progress=_LOCAL_PROGRESS,
    )


def build_http_strategies(content_storage: ContentStoragePort | None = None) -> dict[str, RequestStrategy]:
    resolved_content = content_storage if content_storage is not None else _local_content_storage()
    return build_strategies(
        build_use_cases(resolved_content),
        build_content_use_cases(resolved_content),
        build_chapter_metadata_use_cases(resolved_content),
        build_moderation_use_cases(resolved_content),
    )


def build_local_http_strategies(content_storage: ContentStoragePort | None = None) -> dict[str, RequestStrategy]:
    """Use persistent MySQL metadata when configured, otherwise the in-memory adapters."""
    if configured_database_url() is not None:
        return build_mysql_http_strategies(
            content_storage=content_storage if content_storage is not None else _local_content_storage()
        )
    return build_http_strategies(content_storage)


def build_mysql_http_strategies(
    session_factory: SessionFactory | None = None,
    content_storage: ContentStoragePort | None = None,
) -> dict[str, RequestStrategy]:
    """Build HTTP strategies with SQL-backed novel and chapter metadata."""
    # One transactional factory shared by every repository, so a use case's
    # unit of work spans all of them.
    sessions = TransactionalSessions(session_factory or _mysql_session_factory())
    novels = SqlAlchemyNovelRepository(sessions)
    chapters = SqlAlchemyChapterRepository(sessions)
    progress = SqlAlchemyReadingProgressRepository(sessions)
    queries = SqlAlchemyNovelQueries(sessions)
    genres = SqlAlchemyGenreRepository(sessions)
    resolved_content = content_storage if content_storage is not None else _s3_content_storage()
    return build_strategies(
        NovelUseCases(
            novels=novels,
            library=SqlAlchemyLibraryRepository(sessions),
            ids=UuidIdGenerator(),
            clock=SystemClock(),
            chapters=chapters,
            queries=queries,
            genres=genres,
            content=resolved_content,
            uow=sessions,
            progress=progress,
            reading=SqlAlchemyReadingQueries(sessions),
        ),
        ChapterContentUseCases(
            novels=novels,
            content=resolved_content,
            clock=SystemClock(),
            chapters=chapters,
            uow=sessions,
        ),
        ChapterMetadataUseCases(
            novels=novels,
            chapters=chapters,
            ids=UuidIdGenerator(),
            content=resolved_content,
            clock=SystemClock(),
            uow=sessions,
            progress=progress,
        ),
        ModerationUseCases(
            novels=novels,
            chapters=chapters,
            content=resolved_content,
            clock=SystemClock(),
            queries=queries,
            genres=genres,
        ),
    )


def build_mysql_use_cases() -> NovelUseCases:
    """Build use cases backed by SQLAlchemy and the configured MySQL database."""
    sessions = TransactionalSessions(_mysql_session_factory())
    return NovelUseCases(
        novels=SqlAlchemyNovelRepository(sessions),
        library=SqlAlchemyLibraryRepository(sessions),
        ids=UuidIdGenerator(),
        clock=SystemClock(),
        chapters=SqlAlchemyChapterRepository(sessions),
        queries=SqlAlchemyNovelQueries(sessions),
        genres=SqlAlchemyGenreRepository(sessions),
        uow=sessions,
        progress=SqlAlchemyReadingProgressRepository(sessions),
        reading=SqlAlchemyReadingQueries(sessions),
    )


def build_mysql_chapter_metadata_use_cases() -> ChapterMetadataUseCases:
    """Build chapter metadata use cases backed by the configured MySQL database."""
    sessions = TransactionalSessions(_mysql_session_factory())
    return ChapterMetadataUseCases(
        novels=SqlAlchemyNovelRepository(sessions),
        chapters=SqlAlchemyChapterRepository(sessions),
        ids=UuidIdGenerator(),
        content=_s3_content_storage(),
        clock=SystemClock(),
        uow=sessions,
        progress=SqlAlchemyReadingProgressRepository(sessions),
    )


def backfill_legacy_chapter_versions(
    session_factory: SessionFactory,
    content_storage: ContentStoragePort,
) -> int:
    """Persist version tracking for chapters written before migration 0006.

    Idempotent: each chapter is updated only while its ``latest_version`` is
    unset. Returns how many chapters were updated.
    """
    sessions = TransactionalSessions(session_factory)
    return backfill_chapter_versions(SqlAlchemyChapterRepository(sessions), content_storage, sessions)


def backfill_published_chapter_word_counts(
    session_factory: SessionFactory,
    content_storage: ContentStoragePort,
) -> int:
    """Store the published word count of published chapters left unset by migration 0008.

    Run after :func:`backfill_legacy_chapter_versions`. Idempotent; returns
    how many chapters were updated.
    """
    return backfill_published_word_counts(SqlAlchemyChapterRepository(TransactionalSessions(session_factory)), content_storage)


def prepare_local_database(database_url: str) -> int:
    """Local startup: apply migrations, then backfill legacy chapter versions and published word counts."""
    initialize_database_schema(database_url)
    updated = backfill_legacy_chapter_versions(_mysql_session_factory(), _local_content_storage())
    backfill_published_chapter_word_counts(_mysql_session_factory(), _local_content_storage())
    return updated


def migrate_mysql_database() -> int:
    """One-off deployment job: migrate ``NOVELS_DB_URL`` and backfill chapter versions from S3.

    The Lambda runner does not migrate at cold start; run this before a
    release that needs new migrations.
    """
    initialize_database_schema(configured_database_url() or DEFAULT_NOVELS_DB_URL)
    updated = backfill_legacy_chapter_versions(_mysql_session_factory(), _s3_content_storage())
    backfill_published_chapter_word_counts(_mysql_session_factory(), _s3_content_storage())
    return updated


@lru_cache(maxsize=1)
def _mysql_session_factory() -> SessionFactory:
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    engine = create_engine(configured_database_url() or DEFAULT_NOVELS_DB_URL)
    return sessionmaker(bind=engine, expire_on_commit=False)


@lru_cache(maxsize=1)
def _s3_content_storage() -> S3ContentStorage:
    """Reuse the S3 client across requests handled by the same Lambda runtime."""
    return S3ContentStorage.from_environment()


def _local_content_storage() -> ContentStoragePort:
    directory = os.getenv("NOVELS_CHAPTER_CONTENT_DIR", "").strip()
    if not directory:
        return _LOCAL_CONTENT
    return _file_content_storage(directory)


@lru_cache(maxsize=8)
def _file_content_storage(directory: str) -> FileContentStorage:
    return FileContentStorage(directory)


class UuidIdGenerator:
    def new_id(self) -> str:
        return str(uuid4())


class SystemClock:
    def utcnow_iso(self) -> str:
        return datetime.now(tz=timezone.utc).isoformat()
