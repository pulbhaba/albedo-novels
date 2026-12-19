"""Persistence adapters for the novel service."""

from albedo_novels_infrastructure.persistence.migrations import MIGRATIONS, Migration, run_migrations
from albedo_novels_infrastructure.persistence.sqlalchemy import (
    Base,
    ChapterRow,
    GenreRow,
    LibraryEntryRow,
    NovelGenreRow,
    NovelRow,
    NovelTagRow,
    ReadingProgressRow,
    SqlAlchemyChapterRepository,
    SqlAlchemyGenreRepository,
    SqlAlchemyLibraryRepository,
    SqlAlchemyNovelQueries,
    SqlAlchemyNovelRepository,
    SqlAlchemyReadingProgressRepository,
    SqlAlchemyReadingQueries,
    TransactionalSessions,
)
from albedo_novels_infrastructure.persistence.in_memory import (
    InMemoryChapterRepository, InMemoryLibraryRepository, InMemoryNovelRepository, InMemoryReadingProgressRepository,
)

__all__ = [
    "Base",
    "ChapterRow",
    "GenreRow",
    "MIGRATIONS",
    "Migration",
    "NovelGenreRow",
    "NovelTagRow",
    "SqlAlchemyGenreRepository",
    "SqlAlchemyNovelQueries",
    "run_migrations",
    "InMemoryChapterRepository",
    "InMemoryLibraryRepository",
    "InMemoryNovelRepository",
    "InMemoryReadingProgressRepository",
    "ReadingProgressRow",
    "SqlAlchemyReadingProgressRepository",
    "SqlAlchemyReadingQueries",
    "LibraryEntryRow",
    "NovelRow",
    "SqlAlchemyLibraryRepository",
    "SqlAlchemyChapterRepository",
    "SqlAlchemyNovelRepository",
    "TransactionalSessions",
]
