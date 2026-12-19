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
    SqlAlchemyChapterRepository,
    SqlAlchemyGenreRepository,
    SqlAlchemyLibraryRepository,
    SqlAlchemyNovelQueries,
    SqlAlchemyNovelRepository,
    TransactionalSessions,
)
from albedo_novels_infrastructure.persistence.in_memory import (
    InMemoryChapterRepository, InMemoryLibraryRepository, InMemoryNovelRepository,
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
    "LibraryEntryRow",
    "NovelRow",
    "SqlAlchemyLibraryRepository",
    "SqlAlchemyChapterRepository",
    "SqlAlchemyNovelRepository",
    "TransactionalSessions",
]
